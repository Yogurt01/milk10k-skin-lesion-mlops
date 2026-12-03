#!/usr/bin/env bash
# Terraform checks for the Jenkins stage "Terraform" (Jenkinsfile; ci/README.md). Static checks only: never plan or
# apply, no backend, no cloud credentials, no project ID (`terraform validate` does not configure the provider).
#
#   scripts/ci_tf_check.sh     fmt -check, init -backend=false with the committed lock file, validate, tflint
#
# Exit codes: 0 = all checks passed; 1 = a finding (the stage turns the build red): unformatted files, validate errors,
# tflint findings, a lock file that would have to change, init or `tflint --init` failing while the host answers, or a
# workspace the checks changed; 3 = the checks could not run (the stage turns the build UNSTABLE, never green): a tool
# missing, or init / `tflint --init` failing while a 10 s probe to the download host fails as well.
# Caches outside the workspace (TF_CHECK_CACHE, default $JENKINS_HOME/caches/terraform): the provider and the tflint
# ruleset are downloaded once, and the Hygiene stage never sees a file of this check. Research model, not a medical
# device.
set -uo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT" || exit 3
TF_DIR="deploy/terraform"
CACHE="${TF_CHECK_CACHE:-${JENKINS_HOME:-$HOME/.cache}/caches/terraform}"
export TF_DATA_DIR="$CACHE/data"                  # .terraform of this check, not in the workspace
export TF_PLUGIN_CACHE_DIR="$CACHE/providers"     # the google provider, downloaded once
export TFLINT_PLUGIN_DIR="$CACHE/tflint-plugins"  # the tflint Google ruleset, downloaded once
export CHECKPOINT_DISABLE=1 TF_IN_AUTOMATION=1
REGISTRY_PROBE="${TF_CHECK_REGISTRY_URL:-https://registry.terraform.io/.well-known/terraform.json}"
GITHUB_PROBE="${TF_CHECK_GITHUB_URL:-https://github.com}"

say() { echo "terraform-check: $*"; }
fail() { say "FAILED: $*"; exit 1; }
unable() { say "COULD NOT RUN: $* (not a pass: the build is marked UNSTABLE)"; exit 3; }
reachable() { curl -fsS -o /dev/null --max-time 10 "$1" >/dev/null 2>&1; }

for tool in terraform tflint; do
    command -v "$tool" >/dev/null || unable "$tool is not installed"
done
mkdir -p "$TF_DATA_DIR" "$TF_PLUGIN_CACHE_DIR" "$TFLINT_PLUGIN_DIR" || unable "cannot create the cache under $CACHE"
before="$(git status --porcelain --untracked-files=all)"
say "$(terraform version | head -1), $(tflint --version | head -1)"

terraform -chdir="$TF_DIR" fmt -check -recursive -diff || fail "terraform fmt: the files above are not formatted (run terraform fmt)"
if ! terraform -chdir="$TF_DIR" init -backend=false -input=false -lockfile=readonly -no-color; then
    reachable "$REGISTRY_PROBE" || unable "terraform init could not reach the provider registry"
    fail "terraform init (the committed lock file or the configuration, above)"
fi
terraform -chdir="$TF_DIR" validate -no-color || fail "terraform validate (above)"
if ! tflint --chdir="$TF_DIR" --init; then
    reachable "$GITHUB_PROBE" || unable "tflint --init could not reach GitHub for the ruleset"
    fail "tflint --init (above)"
fi
tflint --chdir="$TF_DIR" --format compact || fail "tflint findings (above)"

after="$(git status --porcelain --untracked-files=all)"
[ "$before" = "$after" ] || fail "the checks changed the workspace (git status differs)"
say "OK: fmt, init with the committed lock file (no backend), validate, tflint"
