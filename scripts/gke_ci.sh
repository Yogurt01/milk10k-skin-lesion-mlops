#!/usr/bin/env bash
# The Jenkins stage "GKE deploy" (Jenkinsfile; deploy/README.md). Runs inside the Jenkins container with kubectl, Helm,
# the Docker CLI and curl; it needs no gcloud, Terraform or Python of its own (the verify step runs the pipeline's
# smoke and parity tests through scripts/k8s_deploy.sh, as the Kubernetes stage does).
#
#   scripts/gke_ci.sh check-static            the four static values and the CA are present (before the prompt)
#   scripts/gke_ci.sh check-token PROMPT_EPOCH token present, minted at most 600 s ago, written after the prompt
#   scripts/gke_ci.sh push TAG                push milk10k-api:TAG to the registry as <repo>:TAG (immutable tags)
#   scripts/gke_ci.sh deploy TAG              helm upgrade --install with values-gke.yaml, rollback on failure, rollout
#   scripts/gke_ci.sh verify TAG              smoke test + HTTP parity through a port-forward to a ready Pod of TAG
#   scripts/gke_ci.sh cleanup                 remove the temporary kubeconfig, Docker config and local registry tag
#
# Environment (Jenkins secret-text credentials, masked in the console): GKE_PROJECT, GKE_ENDPOINT, GKE_IMAGE_REPO,
# GKE_MODEL_BUCKET. From the mounted directory GKE_CI_DIR (default /run/secrets/gke, read-only): ca, token, minted_at.
# The token is written by the owner on the host (make gke-ci-token) while the build waits at the approval prompt. It
# never becomes a process argument: it reaches kubectl and Helm through a kubeconfig file and docker login through
# stdin. Every command's output passes through a mask (project, e-mail addresses, IPv4). Research model, not a medical
# device.
{ set +x; } 2>/dev/null                  # no command trace, even when started with SHELLOPTS=xtrace
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
CI_DIR="${GKE_CI_DIR:-/run/secrets/gke}"
WORK="${GKE_CI_WORK:-${WORKSPACE:-$ROOT}/.gke-ci}"     # temporary, mode 700, removed by cleanup
K8S_DEPLOY="${GKE_CI_K8S_DEPLOY:-scripts/k8s_deploy.sh}"
NAMESPACE="milk10k"
RELEASE="milk10k-api"
CHART="k8s/milk10k-api"
LOCAL_IMAGE="milk10k-api"
MAX_AGE="${GKE_TOKEN_MAX_AGE:-600}"     # a token older than this when the deploy starts is refused
LIFETIME=3600                           # an impersonated access token lives 1 hour

die() { echo "gke-ci: ERROR: $*" >&2; exit 1; }
log() { echo "gke-ci: $*"; }

# Hide the project ID, e-mail addresses (the CI service account's contains the project ID) and IPv4 addresses (the
# control-plane endpoint). Jenkins masks the credential values too; this also covers output it does not know about.
mask() {
    local p="${GKE_PROJECT:-}"
    case "$p" in *[!a-z0-9-]*) p="" ;; esac   # a project ID is [a-z0-9-] only, so it is safe inside the pattern
    sed -E -e 's/[^][[:space:]"'"'"'<>()]+@[^][[:space:]"'"'"'<>()]+/<email>/g' \
        -e "${p:+s/$p/<project>/g}" -e 's/[0-9]{1,3}(\.[0-9]{1,3}){3}/x.x.x.x/g'
}

# Run a command with its output (stdout and stderr) only through mask; keep its exit status.
run() {
    local rc=0
    "$@" 2>&1 | mask || rc=$?
    return "$rc"
}

need_tag() { [ -n "${1:-}" ] || die "an image tag is required"; }

check_static() {
    local name missing=""
    for name in GKE_PROJECT GKE_ENDPOINT GKE_IMAGE_REPO GKE_MODEL_BUCKET; do
        [ -n "${!name:-}" ] || missing="$missing $name"
    done
    [ -s "$CI_DIR/ca" ] || missing="$missing ca"
    [ -z "$missing" ] || die "static values empty:$missing. On the host: make gke-ci-static, then restart Jenkins (make ci-down ci-up); see deploy/README.md"
    log "static values present"
}

check_token() {
    local prompt="${1:-}" minted now age mtime
    case "$prompt" in "" | *[!0-9]*) die "check-token needs the time the prompt appeared (epoch seconds)" ;; esac
    [ -s "$CI_DIR/token" ] || die "no token in the mounted directory: run make gke-ci-token on the host while the build waits, then approve"
    minted="$(cat "$CI_DIR/minted_at" 2>/dev/null || true)"
    case "$minted" in "" | *[!0-9]*) die "no valid minted_at next to the token: run make gke-ci-token again" ;; esac
    now="$(date -u +%s)"
    age=$((now - minted))
    [ "$age" -le "$MAX_AGE" ] || die "the token was minted $((age / 60)) min ago (limit $((MAX_AGE / 60)) min): run make gke-ci-token and start a new build"
    mtime="$(stat -c %Y "$CI_DIR/token")"
    [ "$mtime" -ge "$prompt" ] || die "the token file was written before the approval prompt appeared: run make gke-ci-token while the build waits"
    log "token ok: about $(((LIFETIME - age) / 60)) min left"
}

work_dir() { (umask 077; mkdir -p "$WORK"); chmod 700 "$WORK"; }

# kubeconfig made of the endpoint, the CA and the token. printf is a shell builtin and cat only gets file names, so
# none of these values is the argument of a process.
kubeconfig() {
    [ -s "$CI_DIR/token" ] || die "no token in the mounted directory"
    work_dir
    (umask 077; printf 'apiVersion: v1\nkind: Config\nclusters:\n- name: gke\n  cluster:\n    server: https://%s\n    certificate-authority-data: %s\nusers:\n- name: milk10k-ci\n  user:\n    token: %s\ncontexts:\n- name: gke-ci\n  context:\n    cluster: gke\n    user: milk10k-ci\n    namespace: %s\ncurrent-context: gke-ci\n' \
        "$GKE_ENDPOINT" "$(cat "$CI_DIR/ca")" "$(cat "$CI_DIR/token")" "$NAMESPACE" > "$WORK/kubeconfig")
    chmod 600 "$WORK/kubeconfig"
    export KUBECONFIG="$WORK/kubeconfig"
}

push() {
    local tag="${1:-}" host
    need_tag "$tag"
    check_static >/dev/null
    [ -s "$CI_DIR/token" ] || die "no token in the mounted directory"
    docker image inspect "$LOCAL_IMAGE:$tag" >/dev/null 2>&1 || die "local image $LOCAL_IMAGE:$tag not found"
    work_dir
    export DOCKER_CONFIG="$WORK/docker"
    (umask 077; mkdir -p "$DOCKER_CONFIG")
    host="${GKE_IMAGE_REPO%%/*}"
    run docker login -u oauth2accesstoken --password-stdin "https://$host" < "$CI_DIR/token" \
        || die "docker login to the registry failed"
    docker tag "$LOCAL_IMAGE:$tag" "$GKE_IMAGE_REPO:$tag"
    printf '%s\n' "$GKE_IMAGE_REPO:$tag" > "$WORK/pushed"
    run docker push "$GKE_IMAGE_REPO:$tag" || die "push of ${GKE_IMAGE_REPO##*/}:$tag failed"
    docker image rm "$GKE_IMAGE_REPO:$tag" >/dev/null 2>&1 || true
    log "pushed ${GKE_IMAGE_REPO##*/}:$tag"
}

deploy() {
    local tag="${1:-}"
    need_tag "$tag"
    check_static >/dev/null
    kubeconfig
    # The same values as scripts/gke.sh deploy; the Service stays as the chart's default (ClusterIP).
    run helm upgrade --install "$RELEASE" "$CHART" -n "$NAMESPACE" -f k8s/values-gke.yaml \
        --set "image.tag=$tag" --set "image.repository=$GKE_IMAGE_REPO" --set "model.gcs.bucket=$GKE_MODEL_BUCKET" \
        --rollback-on-failure --timeout 10m || die "deploy of ${GKE_IMAGE_REPO##*/}:$tag failed (Helm rolled back)"
    run kubectl -n "$NAMESPACE" rollout status "deployment/$RELEASE" --timeout=300s || die "rollout not complete"
    log "deployed ${GKE_IMAGE_REPO##*/}:$tag"
}

verify() {
    local tag="${1:-}"
    need_tag "$tag"
    check_static >/dev/null
    kubeconfig
    # The Kubernetes stage's own smoke and parity step, pointed at the GKE Pods (registry image name, own report files).
    K8S_IMAGE="$GKE_IMAGE_REPO" K8S_NAMESPACE="$NAMESPACE" K8S_RELEASE="$RELEASE" \
        K8S_PARITY_JUNIT=reports/junit-parity-gke.xml K8S_SMOKE_LOG=reports/smoke-gke.log \
        K8S_PF_LOG=reports/gke-port-forward.log run "$K8S_DEPLOY" test "$tag" || die "smoke or parity on GKE failed"
    log "smoke and parity passed on GKE for ${GKE_IMAGE_REPO##*/}:$tag"
}

cleanup() {
    if [ -s "$WORK/pushed" ]; then
        docker image rm "$(cat "$WORK/pushed")" >/dev/null 2>&1 || true
    fi
    rm -rf "$WORK"
    log "clean-up done (temporary kubeconfig, Docker config and local registry tag removed)"
}

cmd="${1:-}"; shift || true
case "$cmd" in
    check-static) check_static ;;
    check-token) check_token "${1:-}" ;;
    push) push "${1:-}" ;;
    deploy) deploy "${1:-}" ;;
    verify) verify "${1:-}" ;;
    cleanup) cleanup ;;
    *) sed -n '2,19p' "$0" >&2; exit 2 ;;
esac
