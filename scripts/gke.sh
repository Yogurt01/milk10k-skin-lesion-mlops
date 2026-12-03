#!/usr/bin/env bash
# The GKE test (deploy/README.md): one script behind the `make gke-*` targets. Every kubectl and Helm call names the
# GKE context explicitly and every gcloud call names the project and runs in its own gcloud configuration, so a
# command can never land on the local minikube cluster or on another Google Cloud project.
#
#   scripts/gke.sh render              offline: helm template with the GKE values and placeholders (+ kubeconform)
#   scripts/gke.sh preflight           local checks before anything billable (tools, gcloud configuration, tfvars)
#   scripts/gke.sh credentials         kubeconfig entry for the cluster, renamed to the context milk10k-gke
#   scripts/gke.sh registry-login      Docker credential helper for the registry host (gcloud, no key file)
#   scripts/gke.sh push TAG            tag milk10k-api:TAG with the registry path and push it
#   scripts/gke.sh upload-model        verify the local package, then copy manifest.json + its files to the bucket
#   scripts/gke.sh monitoring          Grafana Secret, kube-prometheus-stack (local + GKE values), dashboard and rules
#   scripts/gke.sh deploy TAG          helm upgrade --install with values-gke.yaml; prints each Pod's sha256 check
#   scripts/gke.sh test                smoke test (and the sample-lesion parity test if present) through a port-forward
#   scripts/gke.sh expose CIDR         LoadBalancer reachable only from CIDR (e.g. your IP/32), then curl /health
#   scripts/gke.sh unexpose            back to ClusterIP (removes the load balancer)
#   scripts/gke.sh down                uninstall the releases (skipped if the cluster is unreachable), wait for the load
#                                      balancer to go, terraform destroy, local clean-up, leftover check
#   scripts/gke.sh leftovers           list everything billable that is left in the project; works without the state
#   scripts/gke.sh ci-static           Jenkins GKE stage: project, endpoint, CA, image repo, bucket into ci/secrets/gke/
#   scripts/gke.sh ci-token            mint a 1-hour token of the CI service account (impersonation) into ci/secrets/gke/
#   scripts/gke.sh ci-token-clean [--all]  remove the token (--all: also the static values and the rendered RBAC)
#   scripts/gke.sh ci-rbac             render + apply the CI Role/RoleBinding (admin context), then can-i yes/no checks
#   scripts/gke.sh ci-preflight TAG    with the real CI token: pods in milk10k, kube-system forbidden, push of a test tag
#
# Settings (environment): GKE_PROJECT (default: Terraform output, needed by `leftovers` when the state is gone),
# GKE_REGION (default us-central1), GKE_GCLOUD_CONFIG (gcloud configuration, default milk10k), KPS_CHART (from the
# Makefile), REPLICAS (optional override), GKE_CI_DIR (default ci/secrets/gke), GKE_CI_RENDER_DIR (default k8s/rendered).
# Never prints a credential; the CI token only travels through files, stdin and variables, never as an argument.
# Research model, not a medical device.
{ set +x; } 2>/dev/null                  # no command trace, even when started with SHELLOPTS=xtrace (values below)
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
TF_DIR="deploy/terraform"
CONTEXT="milk10k-gke"
NAMESPACE="milk10k"
RELEASE="milk10k-api"
CHART="k8s/milk10k-api"
MODEL_DIR="${MODEL_DIR:-artifacts/model_package/final-P1a-kg-onnx}"
REGION="${GKE_REGION:-us-central1}"
export CLOUDSDK_ACTIVE_CONFIG_NAME="${GKE_GCLOUD_CONFIG:-milk10k}"
export CHECKPOINT_DISABLE=1              # no Terraform version check calls
WAIT_STEP="${GKE_WAIT_STEP:-5}"          # seconds between polls (tests set 0)
CI_DIR="${GKE_CI_DIR:-$ROOT/ci/secrets/gke}"            # mounted read-only into Jenkins as a directory
CI_RENDER_DIR="${GKE_CI_RENDER_DIR:-$ROOT/k8s/rendered}" # gitignored: rendered files hold the project ID
CI_STATIC=(project endpoint ca image_repo model_bucket)
CI_RBAC_TEMPLATE="k8s/ci-rbac-gke.yaml.tmpl"
TOKEN_LIFETIME=3600                      # an impersonated access token lives 1 hour (no --lifetime)
RETRY_STEP="${GKE_RETRY_STEP:-5}"        # first backoff while IAM propagates; doubles (tests set 0)
RETRY_MAX="${GKE_RETRY_MAX:-300}"        # give up after about 5 minutes of backoff

die() { echo "gke: ERROR: $*" >&2; exit 1; }
log() { echo "gke: $*"; }
kc() { kubectl --context "$CONTEXT" "$@"; }
hc() { helm --kube-context "$CONTEXT" "$@"; }
tf_out() { terraform -chdir="$TF_DIR" output -raw "$1" 2>/dev/null; }
project() {
    local p="${GKE_PROJECT:-$(tf_out project_id || true)}"
    [ -n "$p" ] || die "project unknown: no Terraform state here; set GKE_PROJECT=<project id>"
    echo "$p"
}
gc() { gcloud --project "$(project)" --quiet "$@"; }
need_tag() { [ -n "${1:-}" ] || die "an image tag is required (a pinned tag, never latest)"; }

render() {
    local out; out="$(mktemp -d)"
    local args=(template "$RELEASE" "$CHART" -n "$NAMESPACE" -f k8s/values-gke.yaml --set image.tag=0-0000000
        --set image.repository=us-central1-docker.pkg.dev/example-project/milk10k/milk10k-api
        --set model.gcs.bucket=example-project-milk10k-model --api-versions monitoring.coreos.com/v1/ServiceMonitor)
    helm "${args[@]}" > "$out/gke.yaml"
    helm "${args[@]}" --set service.type=LoadBalancer --set 'service.loadBalancerSourceRanges[0]=203.0.113.10/32' \
        > "$out/gke-lb.yaml"
    log "rendered: $(grep -c '^kind:' "$out/gke.yaml") objects ($(grep '^kind:' "$out/gke.yaml" | cut -d' ' -f2 | paste -sd' '))"
    if grep -q 'hostPath' "$out/gke.yaml"; then die "the GKE render contains a hostPath volume"; fi
    if command -v kubeconform >/dev/null; then
        # Newest published schemas are older than the cluster's Kubernetes version; CRDs (ServiceMonitor) are skipped.
        kubeconform -strict -summary -kubernetes-version "${KUBECONFORM_K8S:-1.34.12}" -ignore-missing-schemas \
            "$out/gke.yaml" "$out/gke-lb.yaml"
    else
        log "kubeconform not installed: schema check skipped"
    fi
    rm -rf "$out"
}

preflight() {
    local t
    for t in terraform gcloud kubectl helm docker; do command -v "$t" >/dev/null || die "$t not found"; done
    gcloud config configurations describe "$CLOUDSDK_ACTIVE_CONFIG_NAME" >/dev/null 2>&1 \
        || die "gcloud configuration $CLOUDSDK_ACTIVE_CONFIG_NAME missing (deploy/README.md, phase B step 4)"
    [ -n "$(gcloud config get account 2>/dev/null)" ] || die "no account in gcloud configuration $CLOUDSDK_ACTIVE_CONFIG_NAME"
    local configured; configured="$(gcloud config get project 2>/dev/null)"
    [ -f "$TF_DIR/terraform.tfvars" ] || die "$TF_DIR/terraform.tfvars missing (copy terraform.tfvars.example)"
    [ "$(stat -c %a "$TF_DIR/terraform.tfvars")" = 600 ] || die "$TF_DIR/terraform.tfvars must have mode 600"
    git check-ignore -q "$TF_DIR/terraform.tfvars" || die "$TF_DIR/terraform.tfvars is not gitignored"
    local want; want="$(sed -n 's/^project_id *= *"\(.*\)"/\1/p' "$TF_DIR/terraform.tfvars")"
    [ "$configured" = "$want" ] || die "gcloud configuration project and terraform.tfvars project_id differ"
    log "preflight OK: gcloud configuration $CLOUDSDK_ACTIVE_CONFIG_NAME (account set), project matches tfvars"
}

credentials() {
    local zone name; zone="$(tf_out zone)"; name="$(tf_out cluster_name)"
    kubectl config delete-context "$CONTEXT" >/dev/null 2>&1 || true
    gc container clusters get-credentials "$name" --zone "$zone"
    # get-credentials makes the new context the current one: rename that one, whatever name gcloud gave it.
    kubectl config rename-context "$(kubectl config current-context)" "$CONTEXT"
    kc get nodes
}

registry_login() { gcloud auth configure-docker "${REGION}-docker.pkg.dev" --quiet; }

push() {
    local tag="$1"; need_tag "$tag"
    local repo; repo="$(tf_out image_repository)" || die "no Terraform output image_repository"
    docker image inspect "milk10k-api:$tag" >/dev/null || die "local image milk10k-api:$tag not found"
    docker tag "milk10k-api:$tag" "$repo:$tag"
    docker push "$repo:$tag"
    # The registry-path tag was only needed for the push; milk10k-api:TAG stays (the image is not deleted).
    docker image rm "$repo:$tag" >/dev/null 2>&1 || true
    gc artifacts docker images list "$repo" --include-tags --format='table(package.basename(),tags,createTime)'
}

upload_model() {
    local bucket; bucket="$(tf_out model_bucket)" || die "no Terraform output model_bucket"
    scripts/fetch_model.sh --check "$MODEL_DIR"
    local files=("$MODEL_DIR/manifest.json")
    mapfile -t -O 1 files < <(python3 -c 'import json,sys; [print(sys.argv[1] + "/" + f) for f in json.load(open(sys.argv[1] + "/manifest.json"))["files"]]' "$MODEL_DIR")
    gc storage cp "${files[@]}" "gs://$bucket/$(basename "$MODEL_DIR")/"
    local n; n="$(gc storage ls "gs://$bucket/$(basename "$MODEL_DIR")/" | wc -l)"
    [ "$n" -eq "${#files[@]}" ] || die "bucket holds $n objects, expected ${#files[@]}"
    log "uploaded ${#files[@]} files to the private bucket (manifest + listed files; gcloud checks each upload's hash)"
}

monitoring() {
    [ -n "${KPS_CHART:-}" ] || die "KPS_CHART not set (run through make gke-monitoring)"
    K8S_PROFILE="$CONTEXT" scripts/k8s_grafana_secret.sh
    hc upgrade --install kps "$KPS_CHART" -n monitoring -f k8s/monitoring/values-kube-prometheus-stack.yaml \
        -f k8s/monitoring/values-kps-gke.yaml --wait --timeout 10m
    kc -n monitoring wait --for=create statefulset/prometheus-kps-kube-prometheus-stack-prometheus --timeout=2m
    kc -n monitoring rollout status statefulset/prometheus-kps-kube-prometheus-stack-prometheus --timeout=5m
    kc apply -k k8s/monitoring
}

deploy() {
    local tag="$1"; need_tag "$tag"
    local repo bucket; repo="$(tf_out image_repository)"; bucket="$(tf_out model_bucket)"
    [ -n "$repo" ] && [ -n "$bucket" ] || die "Terraform outputs missing (run make tf-apply first)"
    local args=(-f k8s/values-gke.yaml --set "image.tag=$tag" --set "image.repository=$repo" --set "model.gcs.bucket=$bucket")
    [ -n "${REPLICAS:-}" ] && args+=(--set "replicaCount=$REPLICAS")
    kc apply -f k8s/namespace.yaml
    local start; start=$(date +%s)
    hc -n "$NAMESPACE" upgrade --install "$RELEASE" "$CHART" "${args[@]}" --rollback-on-failure --timeout 15m
    kc -n "$NAMESPACE" rollout status "deployment/$RELEASE" --timeout=300s
    log "deployed $tag in $(( $(date +%s) - start )) s"
    kc -n "$NAMESPACE" get deploy "$RELEASE"
    kc -n "$NAMESPACE" get pods -l "app.kubernetes.io/instance=$RELEASE" -o wide
    local pod
    for pod in $(kc -n "$NAMESPACE" get pods -l "app.kubernetes.io/instance=$RELEASE" -o name); do
        echo "$pod: $(kc -n "$NAMESPACE" logs "$pod" -c verify-model | tail -1)"
    done
}

test_api() {
    local log port="" base
    log="$(mktemp)"
    kubectl --context "$CONTEXT" -n "$NAMESPACE" port-forward "svc/$RELEASE" ":8000" > "$log" 2>&1 &
    PF_PID=$!
    trap 'kill "$PF_PID" 2>/dev/null || true' EXIT
    for _ in $(seq 1 30); do
        port="$(sed -n 's/^Forwarding from 127\.0\.0\.1:\([0-9][0-9]*\) -> 8000$/\1/p' "$log" | head -1)"
        [ -n "$port" ] && break
        sleep 1
    done
    [ -n "$port" ] || die "the port-forward did not start: $(cat "$log")"
    base="http://127.0.0.1:$port"
    make smoke API_BASE_URL="$base"
    if [ -d training/sample/images ]; then
        REQUIRE_MODEL_PACKAGE=1 make test-container API_BASE_URL="$base" PARITY_JUNIT=reports/junit-parity-gke.xml
    else
        log "no sample lesions (make sample): parity test skipped"
    fi
}

expose() {
    local cidr="${1:-}"
    [ -n "$cidr" ] || die "usage: scripts/gke.sh expose <your public IP>/32"
    hc -n "$NAMESPACE" upgrade "$RELEASE" "$CHART" --reuse-values --set service.type=LoadBalancer \
        --set "service.loadBalancerSourceRanges[0]=$cidr" --wait --timeout 10m
    local ip=""
    for _ in $(seq 1 60); do
        ip="$(kc -n "$NAMESPACE" get svc "$RELEASE" -o jsonpath='{.status.loadBalancer.ingress[0].ip}')"
        [ -n "$ip" ] && break
        sleep "$WAIT_STEP"
    done
    [ -n "$ip" ] || die "no external IP after 60 polls"
    kc -n "$NAMESPACE" get svc "$RELEASE" -o wide
    # The source range (your own IP) is not printed: this output ends up in screenshots.
    log "only the given network may connect; checking /health from here:"
    # The address is assigned before the load balancer forwards traffic: on the first GKE run the first request timed
    # out and one about 2 minutes later answered. Retry for up to GKE_HEALTH_WAIT seconds (default 3 minutes).
    local deadline=$((SECONDS + ${GKE_HEALTH_WAIT:-180})) rc
    while :; do
        if curl -fsS --max-time 10 "http://$ip:8000/health"; then echo; return 0; else rc=$?; fi
        [ "$SECONDS" -lt "$deadline" ] || die "/health did not answer within ${GKE_HEALTH_WAIT:-180} s (curl exit $rc); run make gke-unexpose if you give up"
        log "the load balancer does not answer yet (curl exit $rc): trying again ..."
        sleep "$WAIT_STEP"
    done
}

unexpose() {
    hc -n "$NAMESPACE" upgrade "$RELEASE" "$CHART" --reuse-values --set service.type=ClusterIP \
        --set service.loadBalancerSourceRanges=null --wait --timeout 10m
    kc -n "$NAMESPACE" get svc "$RELEASE"
}

wait_forwarding_rules() {
    # A list that fails is not an empty list: keep trying, and say so at the end.
    local rules
    for _ in $(seq 1 36); do
        if rules="$(gc compute forwarding-rules list --format='value(name)' 2>/dev/null)"; then
            [ -z "$rules" ] && return 0
            log "waiting for the load balancer to be removed ..."
        else
            log "could not list the forwarding rules (login or access?): trying again ..."
        fi
        sleep "$WAIT_STEP"
    done
    log "a forwarding rule may remain: the leftover check below shows it; the last guarantee is deleting the project"
}

local_cleanup() {
    local host="${REGION}-docker.pkg.dev" cfg="${DOCKER_CONFIG:-$HOME/.docker}/config.json"
    local rows cluster user shared docker_result kube_result="context not found: cluster and user entries left as they are"
    # The cluster and user names come from the context itself (never assumed from a naming convention). One row per
    # context: "<name> <cluster> <user>". Names only: no credential is read or printed.
    rows="$(kubectl config view -o 'jsonpath={range .contexts[*]}{.name} {.context.cluster} {.context.user}{"\n"}{end}' 2>/dev/null || true)"
    cluster="$(awk -v n="$CONTEXT" '$1 == n { print $2 }' <<<"$rows")"
    user="$(awk -v n="$CONTEXT" '$1 == n { print $3 }' <<<"$rows")"
    if [ -n "$cluster" ] || [ -n "$user" ]; then
        kube_result="context removed"
        kubectl config delete-context "$CONTEXT" >/dev/null 2>&1 || true
        # An entry that another context still uses stays.
        shared="$(awk -v n="$CONTEXT" -v c="$cluster" '$1 != n && $2 == c' <<<"$rows")"
        if [ -n "$cluster" ] && [ -z "$shared" ]; then
            kubectl config delete-cluster "$cluster" >/dev/null 2>&1 || true
            kube_result="$kube_result, cluster entry removed"
        fi
        shared="$(awk -v n="$CONTEXT" -v u="$user" '$1 != n && $3 == u' <<<"$rows")"
        if [ -n "$user" ] && [ -z "$shared" ]; then
            kubectl config delete-user "$user" >/dev/null 2>&1 || true
            kube_result="$kube_result, user entry removed"
        fi
    fi
    # The credential helper line that `gcloud auth configure-docker` wrote. The file is parsed and written again as
    # JSON (a line delete could leave invalid JSON); every other key stays, in order, with the same permissions. A
    # copy of the original goes to the user's state folder first (outside the repository, owner-only).
    docker_result="$(python3 - "$cfg" "$host" <<'PY'
import json, os, shutil, sys, time

path, host = sys.argv[1:3]
try:
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
except FileNotFoundError:
    print("no Docker config file")
    sys.exit(0)
except ValueError:
    print("left as it is (not valid JSON)")
    sys.exit(0)
helpers = data.get("credHelpers") if isinstance(data, dict) else None
if not isinstance(helpers, dict) or host not in helpers:
    print("not present")
    sys.exit(0)
state = os.path.join(os.environ.get("XDG_STATE_HOME") or os.path.join(os.path.expanduser("~"), ".local", "state"), "milk10k")
os.makedirs(state, mode=0o700, exist_ok=True)
backup = os.path.join(state, "docker-config.json." + time.strftime("%Y%m%dT%H%M%SZ", time.gmtime()))
shutil.copy2(path, backup)  # keeps the permissions
del helpers[host]
if not helpers:
    del data["credHelpers"]
tmp = path + ".tmp"
with open(tmp, "w", encoding="utf-8") as f:
    json.dump(data, f, indent=2, ensure_ascii=False)
    f.write("\n")
os.chmod(tmp, os.stat(path).st_mode & 0o777)
os.replace(tmp, path)
print("removed (a copy of the original is in the user state folder)")
PY
)"
    log "local clean-up: kube $kube_result; Docker credential helper for $host: $docker_result"
}

down() {
    # The Terraform outputs disappear with the state: read the project first, the leftover check needs it.
    local p; p="$(project)"
    export GKE_PROJECT="$p"
    # The Jenkins stage's token and static values first: they are useless without the cluster.
    ci_token_clean --all
    # Kubernetes-created load balancers and disks are not in the Terraform state: remove them first, through the
    # cluster, or `terraform destroy` would leave them behind (still billed). A short timeout: the control plane
    # answers only your public IP (admin_cidrs), so a changed IP must not hang the teardown.
    if timeout 30 kubectl --context "$CONTEXT" get --raw /readyz --request-timeout=10s >/dev/null 2>&1; then
        hc -n "$NAMESPACE" uninstall "$RELEASE" --wait --timeout 5m || true
        hc -n monitoring uninstall kps --wait --timeout 5m || true
        wait_forwarding_rules
    else
        log "cluster not reachable (no context, a timeout, or your public IP changed): the Helm releases are NOT uninstalled."
        log "a load balancer or disk made by Kubernetes may remain: the leftover check below lists it; see deploy/README.md."
    fi
    local rc=0
    terraform -chdir="$TF_DIR" destroy || rc=1
    local_cleanup
    ( leftovers ) || rc=1
    [ "$rc" -eq 0 ] || die "teardown not complete (above): fix it, or delete the project (deploy/README.md, Teardown, step 5)"
}

leftovers() {
    # Lists by project, not from the Terraform state, so it also works when the state is lost.
    local p found=0 failed=0 n what out state; p="$(project)"
    state="$(gcloud projects describe "$p" --format='value(lifecycleState)' 2>/dev/null || true)"
    if [ "$state" = "DELETE_REQUESTED" ]; then
        log "project $p is pending deletion (shut down: its resources are stopped and no longer billed)"
        return 0
    fi
    [ "$state" = "ACTIVE" ] || die "project $p not readable (state '${state:-unknown}'): check the gcloud configuration"
    log "leftovers in project $p (region $REGION):"
    # A list that fails is an error, never a zero: "could not look" must not read as "nothing left". Only stdout is
    # counted: gcloud writes notes such as "Listing items under project ..." to stderr even for an empty list (the
    # first GKE run counted that line as a registry). stderr is shown only when the list fails.
    local errfile; errfile="$(mktemp)"
    check() {
        what="$1"; shift
        if ! out="$("$@" 2>"$errfile")"; then
            printf '  %-28s %s\n' "$what" "ERROR (could not list)"
            sed 's/^/      /' "$errfile"
            failed=1
            return 0
        fi
        n="$(printf '%s' "$out" | grep -c . || true)"
        printf '  %-28s %s\n' "$what" "$n"
        [ "$n" -eq 0 ] || { printf '%s\n' "$out" | sed 's/^/      /'; found=1; }
    }
    check "GKE clusters" gc container clusters list --format='value(name,location)'
    check "VM instances" gc compute instances list --format='value(name,zone)'
    check "disks" gc compute disks list --format='value(name,zone,sizeGb)'
    check "snapshots" gc compute snapshots list --format='value(name)'
    check "forwarding rules" gc compute forwarding-rules list --format='value(name,region,IPAddress)'
    check "target pools" gc compute target-pools list --format='value(name,region)'
    check "backend services" gc compute backend-services list --format='value(name)'
    check "external IP addresses" gc compute addresses list --format='value(name,address,status)'
    check "registries ($REGION)" gc artifacts repositories list --location="$REGION" --format='value(name)'
    check "buckets" gc storage buckets list --format='value(name)'
    rm -f "$errfile"
    [ "$failed" -eq 0 ] || die "some lists failed (above); nothing is proven: fix access or delete the project"
    [ "$found" -eq 0 ] || die "resources left (above): remove them, or delete the project"
    log "nothing billable found by these lists; last step: gcloud projects delete $p"
}

# --- Jenkins GKE stage: host side (deploy/README.md) --------------------------------------------------------------
# The pipeline reads ci/secrets/gke/ through a read-only mount and never deletes anything there; these subcommands
# write and remove its files. The token never appears as a process argument, in a trace or in any output.

rel() { echo "${1#"$ROOT"/}"; }

# Hide what must never reach a terminal, a log or a screenshot: e-mail addresses (the CI service account's e-mail
# contains the project ID), the project ID itself (MASK_PROJECT) and IPv4 addresses (the control-plane endpoint).
mask() {
    local p="${MASK_PROJECT:-}"
    case "$p" in *[!a-z0-9-]*) p="" ;; esac   # a project ID is [a-z0-9-] only, so it is safe inside the pattern
    sed -E -e 's/[^][[:space:]"'"'"'<>()]+@[^][[:space:]"'"'"'<>()]+/<email>/g' \
        -e "${p:+s/$p/<project>/g}" -e 's/[0-9]{1,3}(\.[0-9]{1,3}){3}/x.x.x.x/g'
}

# Run a command; print its output (stdout and stderr together) only through mask; keep its exit status.
run_masked() {
    local out rc=0
    out="$("$@" 2>&1)" || rc=$?
    [ -z "$out" ] || printf '%s\n' "$out" | mask
    return "$rc"
}

ci_dir() { (umask 077; mkdir -p "$CI_DIR"); chmod 700 "$CI_DIR"; }

# Write one value into ci/secrets/gke/<name>, in place (">" keeps the file, so a bind mount keeps seeing it), mode 600.
# printf is a shell builtin: the value is never the argument of another process.
ci_write() {
    local f="$CI_DIR/$1"
    (umask 077; printf '%s' "$2" > "$f")
    chmod 600 "$f"
}

ci_static() {
    local p repo="" bucket="" ep="" ca=""
    p="$(project)"; MASK_PROJECT="$p"
    repo="$(tf_out image_repository)" || true
    bucket="$(tf_out model_bucket)" || true
    ep="$(tf_out ci_endpoint)" || true
    ca="$(tf_out ci_cluster_ca)" || true
    [ -n "$repo" ] && [ -n "$bucket" ] && [ -n "$ep" ] && [ -n "$ca" ] \
        || die "Terraform outputs missing (image_repository, model_bucket, ci_endpoint, ci_cluster_ca): run make tf-apply first"
    ci_dir
    ci_write project "$p"
    ci_write endpoint "$ep"
    ci_write ca "$ca"
    ci_write image_repo "$repo"
    ci_write model_bucket "$bucket"
    log "CI static values written to $(rel "$CI_DIR") (${#CI_STATIC[@]} files, mode 600; no value printed)"
}

# Seconds the token has left, from minted_at (time-based: the primary expiry check).
token_left() {
    local minted now
    minted="$(cat "$CI_DIR/minted_at" 2>/dev/null || true)"
    case "$minted" in "" | *[!0-9]*) die "no valid $(rel "$CI_DIR")/minted_at: run make gke-ci-token" ;; esac
    now="$(date -u +%s)"
    echo $((TOKEN_LIFETIME - (now - minted)))
}

# Identity only (expiry is time-based): ask Google whose token it is and compare with the CI service account.
# Warns when tokeninfo cannot be reached; stops (and removes the token) when it names another identity or rejects it.
token_identity() {
    local sa="$1" body code email
    body="$(mktemp)"
    code="$(curl -sS -o "$body" -w '%{http_code}' --max-time 10 \
        --data-urlencode "access_token@$CI_DIR/token" https://oauth2.googleapis.com/tokeninfo 2>/dev/null)" || code="000"
    if [ "$code" = "000" ]; then
        rm -f "$body"; echo "identity NOT checked (tokeninfo unreachable)"; return 0
    fi
    if [ "$code" != "200" ]; then
        rm -f "$body" "$CI_DIR/token" "$CI_DIR/minted_at"
        die "tokeninfo rejected the new token (HTTP $code); token removed"
    fi
    email="$(python3 -c 'import json, sys
try:
    print(json.load(open(sys.argv[1])).get("email", ""))
except ValueError:
    print("")' "$body")"
    rm -f "$body"
    if [ "$email" = "$sa" ]; then
        echo "identity checked"
    elif [ -z "$email" ]; then
        echo "identity NOT checked (no e-mail in the tokeninfo answer)"
    else
        rm -f "$CI_DIR/token" "$CI_DIR/minted_at"
        die "the new token belongs to another identity, not the CI service account; token removed"
    fi
}

ci_token() {
    { set +x; } 2>/dev/null
    local p sa="" err token now identity
    [ -s "$CI_DIR/project" ] || die "no CI static values in $(rel "$CI_DIR"): run make gke-ci-static first"
    p="$(cat "$CI_DIR/project")"; MASK_PROJECT="$p"
    sa="$(tf_out ci_service_account)" || true
    [ -n "$sa" ] || die "Terraform output ci_service_account missing: run make tf-apply first"
    err="$(mktemp)"
    # The token arrives on stdout into a variable: never an argument, never echoed. No --lifetime: 1 hour.
    if ! token="$(gcloud --project "$p" --quiet auth print-access-token --impersonate-service-account="$sa" 2>"$err")"; then
        mask < "$err" >&2; rm -f "$err"
        die "could not mint the CI token (Token Creator binding missing, or IAM still propagating: try again in a minute)"
    fi
    rm -f "$err"
    case "$token" in "" | *[[:space:]]*) die "gcloud returned no usable token" ;; esac
    ci_dir
    now="$(date -u +%s)"
    ci_write token "$token"
    ci_write minted_at "$now"
    unset token
    identity="$(token_identity "$sa")"
    log "CI token written, expires $(date -u -d "@$((now + TOKEN_LIFETIME))" +%H:%M) UTC, $identity"
}

ci_token_clean() {
    local what="token" f
    rm -f "$CI_DIR/token" "$CI_DIR/minted_at"
    if [ "${1:-}" = "--all" ]; then
        for f in "${CI_STATIC[@]}"; do rm -f "$CI_DIR/$f"; done
        rm -f "$CI_RENDER_DIR/ci-rbac-gke.yaml"
        # The directory stays (empty, the user's, mode 700): Docker would create a missing bind-mount source as root.
        what="token and static values"
    fi
    log "CI $what removed from $(rel "$CI_DIR") (also fine when there was nothing to remove)"
}

# can-i as the CI identity, through the admin context (only a check of the RBAC rules, not of the real token).
# A subresource is written resource/sub (pods/log) but passed as --subresource: `can-i create pods/portforward` would
# mean "a pod named portforward" (seen on the real cluster). Counts go to CANI_TOTAL, CANI_MATCHED, CANI_SKIPPED.
CANI_TOTAL=0; CANI_MATCHED=0; CANI_SKIPPED=0
can_i_label() { echo "$1 $2$([ "$3" = "-" ] || echo " in $3")"; }
can_i() {
    local want="$1" verb="$2" res="$3" ns="$4" got args
    args=("$verb" "${res%%/*}")
    [ "$res" = "${res%%/*}" ] || args+=("--subresource=${res#*/}")
    [ "$ns" = "-" ] || args+=(-n "$ns")
    CANI_TOTAL=$((CANI_TOTAL + 1))
    got="$(kc auth can-i "${args[@]}" --as "$CI_SA" 2>/dev/null)" || true
    got="${got%%[[:space:]]*}"
    printf '  can-i %-44s %-3s (expected %s)\n' "$(can_i_label "$verb" "$res" "$ns")" "${got:-?}" "$want"
    [ "$got" = "$want" ] || return 1
    CANI_MATCHED=$((CANI_MATCHED + 1))
}
can_i_skip() {
    CANI_TOTAL=$((CANI_TOTAL + 1)); CANI_SKIPPED=$((CANI_SKIPPED + 1))
    printf '  can-i %-44s skipped: %s\n' "$(can_i_label "$1" "$2" "$3")" "$4"
}

ci_rbac() {
    local p out bad=0
    p="$(project)"; MASK_PROJECT="$p"
    CI_SA="$(tf_out ci_service_account)" || true
    [ -n "$CI_SA" ] || die "Terraform output ci_service_account missing: run make tf-apply first"
    case "$CI_SA" in *[!A-Za-z0-9@.-]*) die "unexpected characters in the CI service account name" ;; esac
    (umask 077; mkdir -p "$CI_RENDER_DIR")
    out="$CI_RENDER_DIR/ci-rbac-gke.yaml"
    (umask 077; sed "s|<ci-service-account-email>|$CI_SA|" "$CI_RBAC_TEMPLATE" > "$out")
    chmod 600 "$out"
    if grep -q '<ci-service-account-email>' "$out"; then die "the RBAC template was not filled in"; fi
    run_masked kc apply -f "$out"
    log "CI Role and RoleBinding applied in namespace $NAMESPACE (rendered file $(rel "$out"), gitignored)"
    log "can-i checks as the CI service account (RBAC rules only; make gke-ci-preflight tests the real token):"
    can_i yes patch deployments "$NAMESPACE" || bad=1
    can_i yes create services "$NAMESPACE" || bad=1
    can_i yes create secrets "$NAMESPACE" || bad=1
    can_i yes create serviceaccounts "$NAMESPACE" || bad=1
    can_i yes list pods "$NAMESPACE" || bad=1
    can_i yes get pods/log "$NAMESPACE" || bad=1
    can_i yes create pods/portforward "$NAMESPACE" || bad=1
    # The chart renders its ServiceMonitor only when the CRD exists (no monitoring stack: nothing to check).
    if kc get crd servicemonitors.monitoring.coreos.com >/dev/null 2>&1; then
        can_i yes patch servicemonitors.monitoring.coreos.com "$NAMESPACE" || bad=1
    else
        can_i_skip patch servicemonitors.monitoring.coreos.com "$NAMESPACE" "no ServiceMonitor CRD"
    fi
    can_i no create pods "$NAMESPACE" || bad=1
    can_i no create pods/exec "$NAMESPACE" || bad=1
    can_i no list pods kube-system || bad=1
    can_i no get secrets kube-system || bad=1
    can_i no create namespaces - || bad=1
    can_i no list nodes - || bad=1
    local checked=$((CANI_TOTAL - CANI_SKIPPED))
    [ "$bad" -eq 0 ] || die "the CI identity's rights differ from the plan (above): $CANI_MATCHED of $checked checks matched, $CANI_SKIPPED skipped"
    log "can-i: $CANI_MATCHED of $checked checks matched the plan, $CANI_SKIPPED skipped"
}

# Retry a command while access is refused (IAM and RBAC need a while to propagate): backoff RETRY_STEP, doubling,
# up to RETRY_MAX seconds (at most 8 tries). Any other failure stops at once. Output only through mask.
retry_access() {
    local what="$1" delay="$RETRY_STEP" waited=0 try=1 out rc
    shift
    while :; do
        rc=0; out="$("$@" 2>&1)" || rc=$?
        if [ "$rc" -eq 0 ]; then RETRIES=$((RETRIES + try - 1)); return 0; fi
        if ! printf '%s' "$out" | grep -qiE 'forbidden|unauthori[sz]ed|denied|permission|(^|[^0-9])40[13]([^0-9]|$)'; then
            printf '%s\n' "$out" | mask >&2
            die "$what failed (not an access error, so no retry)"
        fi
        if [ "$waited" -ge "$RETRY_MAX" ] || [ "$try" -ge 8 ]; then
            printf '%s\n' "$out" | mask >&2
            die "$what still refused after $waited s and $try tries: IAM or RBAC is not in place"
        fi
        log "$what refused (access still propagating?): try $((try + 1)) in $delay s"
        sleep "$delay"
        waited=$((waited + delay)); delay=$((delay * 2)); try=$((try + 1))
    done
}

ci_docker_login() { docker login -u oauth2accesstoken --password-stdin "https://$1" < "$CI_DIR/token"; }

ci_preflight() {
    { set +x; } 2>/dev/null
    local tag="${1:-}" f left repo host ptag rc out
    need_tag "$tag"
    for f in "${CI_STATIC[@]}" token minted_at; do
        [ -s "$CI_DIR/$f" ] || die "missing $(rel "$CI_DIR")/$f: run make gke-ci-static and make gke-ci-token first"
    done
    MASK_PROJECT="$(cat "$CI_DIR/project")"
    left="$(token_left)"
    [ "$left" -ge 600 ] || die "the CI token has $((left / 60)) min left: mint a new one (make gke-ci-token)"
    docker image inspect "milk10k-api:$tag" >/dev/null 2>&1 || die "local image milk10k-api:$tag not found"
    RETRIES=0
    CI_TMP="$(mktemp -d)"; chmod 700 "$CI_TMP"
    trap 'rm -rf "$CI_TMP"' EXIT
    # A kubeconfig made of the static values and the real token (never kubectl --token). The command substitutions
    # run cat on file names; printf is a builtin, so the token is no process argument.
    (umask 077; printf 'apiVersion: v1\nkind: Config\nclusters:\n- name: gke\n  cluster:\n    server: https://%s\n    certificate-authority-data: %s\nusers:\n- name: milk10k-ci\n  user:\n    token: %s\ncontexts:\n- name: ci\n  context:\n    cluster: gke\n    user: milk10k-ci\n    namespace: %s\ncurrent-context: ci\n' \
        "$(cat "$CI_DIR/endpoint")" "$(cat "$CI_DIR/ca")" "$(cat "$CI_DIR/token")" "$NAMESPACE" > "$CI_TMP/kubeconfig")
    retry_access "kubectl get pods -n $NAMESPACE" kubectl --kubeconfig "$CI_TMP/kubeconfig" get pods -n "$NAMESPACE" -o name
    rc=0; out="$(kubectl --kubeconfig "$CI_TMP/kubeconfig" get pods -n kube-system -o name 2>&1)" || rc=$?
    [ "$rc" -ne 0 ] || die "the CI identity can read namespace kube-system: too much access (check its IAM roles and RBAC)"
    if ! printf '%s' "$out" | grep -qi 'forbidden'; then
        printf '%s\n' "$out" | mask >&2
        die "the kube-system check failed for another reason than Forbidden"
    fi
    repo="$(cat "$CI_DIR/image_repo")"; host="${repo%%/*}"
    export DOCKER_CONFIG="$CI_TMP/docker"
    mkdir -p "$DOCKER_CONFIG"
    retry_access "docker login" ci_docker_login "$host"
    ptag="preflight-$(date -u +%Y%m%dT%H%M%SZ)"
    docker tag "milk10k-api:$tag" "$repo:$ptag"
    retry_access "docker push of the test tag" docker push "$repo:$ptag"
    docker image rm "$repo:$ptag" >/dev/null 2>&1 || true
    log "CI preflight passed with the real token: pods in $NAMESPACE readable, kube-system forbidden, test tag $ptag pushed ($RETRIES retries while access propagated)"
}

cmd="${1:-}"; shift || true
case "$cmd" in
    render) render ;;
    preflight) preflight ;;
    credentials) credentials ;;
    registry-login) registry_login ;;
    push) push "${1:-}" ;;
    upload-model) upload_model ;;
    monitoring) monitoring ;;
    deploy) deploy "${1:-}" ;;
    test) test_api ;;
    expose) expose "${1:-}" ;;
    unexpose) unexpose ;;
    down) down ;;
    leftovers) leftovers ;;
    ci-static) ci_static ;;
    ci-token) ci_token ;;
    ci-token-clean) ci_token_clean "${1:-}" ;;
    ci-rbac) ci_rbac ;;
    ci-preflight) ci_preflight "${1:-}" ;;
    *) sed -n '2,30p' "$0" >&2; exit 2 ;;
esac
