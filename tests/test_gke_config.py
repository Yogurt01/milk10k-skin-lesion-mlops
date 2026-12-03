"""GKE settings (deploy/README.md) without a cloud account: chart renders, chart guards, Terraform safety settings.

The Helm tests need the helm binary (skipped without it); nothing here talks to a cluster or to Google Cloud.
"""

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
CHART = ROOT / "k8s/milk10k-api"
TF = ROOT / "deploy/terraform"
GKE_SETS = [
    "--set", "image.tag=1-abcdef0",
    "--set", "image.repository=us-central1-docker.pkg.dev/example-project/milk10k/milk10k-api",
    "--set", "model.gcs.bucket=example-project-milk10k-model",
]  # fmt: skip

needs_helm = pytest.mark.skipif(shutil.which("helm") is None, reason="helm not installed")


def helm_template(*args: str) -> subprocess.CompletedProcess:
    cmd = ["helm", "template", "milk10k-api", str(CHART), "-n", "milk10k", *args]
    return subprocess.run(cmd, capture_output=True, text=True, cwd=ROOT)


def gke(*extra: str) -> subprocess.CompletedProcess:
    return helm_template("-f", str(ROOT / "k8s/values-gke.yaml"), *GKE_SETS, *extra)


@needs_helm
@pytest.mark.parametrize("values", [[], ["k8s/values-local.yaml"], ["k8s/values-local.yaml", "k8s/values-ci.yaml"]])
def test_local_renders_keep_the_hostpath_model_and_no_new_objects(values):
    args = [a for v in values for a in ("-f", str(ROOT / v))]
    result = helm_template(*args, "--set", "image.tag=1-abcdef0")
    assert result.returncode == 0, result.stderr
    out = result.stdout
    assert "hostPath:" in out
    assert "fetch-model" not in out
    assert "kind: ServiceAccount" not in out
    assert "serviceAccountName" not in out
    assert "loadBalancerSourceRanges" not in out


@needs_helm
def test_gke_render_copies_the_model_from_the_bucket_before_the_sha256_check():
    result = gke()
    assert result.returncode == 0, result.stderr
    out = result.stdout
    assert "hostPath" not in out
    assert "kind: ServiceAccount" in out
    assert "serviceAccountName: milk10k-api" in out
    assert "automountServiceAccountToken: false" in out
    # fetch-model runs first and is pinned by digest; verify-model then checks what it copied.
    assert out.index("- name: fetch-model") < out.index("- name: verify-model") < out.index("- name: api")
    assert re.search(r"image: gcr\.io/google\.com/cloudsdktool/google-cloud-cli:[\w.-]+@sha256:[0-9a-f]{64}", out)
    assert '"gs://example-project-milk10k-model/final-P1a-kg-onnx/*"' in out
    assert "image: us-central1-docker.pkg.dev/example-project/milk10k/milk10k-api:1-abcdef0" in out
    assert "cpu: 1500m" in out
    assert "ephemeral-storage: 3Gi" in out


@needs_helm
@pytest.mark.parametrize(
    ("extra", "message"),
    [
        (["--set", "service.type=LoadBalancer"], "needs service.loadBalancerSourceRanges"),
        (
            ["--set", "service.type=LoadBalancer", "--set", "service.loadBalancerSourceRanges[0]=0.0.0.0/0"],
            "must not contain 0.0.0.0/0",
        ),
        (["--set", "model.gcs.bucket="], "model.gcs.bucket is required"),
        (["--set", "serviceAccount.create=false"], "set serviceAccount.create=true"),
        (["--set", "image.repository="], "image.repository is required"),
        (["--set", "model.gcs.image.digest="], "pin the image by digest"),
    ],
)
def test_gke_render_refuses_unsafe_or_incomplete_values(extra, message):
    result = gke(*extra)
    assert result.returncode != 0
    assert message in result.stderr


@needs_helm
def test_gke_load_balancer_is_limited_to_the_given_network():
    result = gke("--set", "service.type=LoadBalancer", "--set", "service.loadBalancerSourceRanges[0]=203.0.113.10/32")
    assert result.returncode == 0, result.stderr
    assert "type: LoadBalancer\n  loadBalancerSourceRanges:\n    - 203.0.113.10/32" in result.stdout


def test_gke_values_hold_no_project_specific_value():
    text = (ROOT / "k8s/values-gke.yaml").read_text(encoding="utf-8")
    assert re.search(r'^  repository: ""', text, re.M)
    assert re.search(r'^    bucket: ""', text, re.M)
    # Only the pattern in a comment ("<project>"), never a concrete registry path.
    assert not re.search(r"pkg\.dev/[a-z]", text)


def block(text: str, header: str) -> str:
    """The body of a top-level Terraform block (up to the next line that is a lone closing brace)."""
    start = text.index(header)
    end = text.index("\n}\n", start)
    return text[start:end]


def test_model_bucket_is_private_and_destroyed_with_its_content():
    bucket = block((TF / "main.tf").read_text(encoding="utf-8"), 'resource "google_storage_bucket" "model"')
    assert re.search(r"uniform_bucket_level_access\s*=\s*true", bucket)
    assert re.search(r'public_access_prevention\s*=\s*"enforced"', bucket)
    assert re.search(r"force_destroy\s*=\s*true", bucket)
    assert re.search(r"retention_duration_seconds\s*=\s*0", bucket)  # no soft-deleted copy left behind
    assert "allUsers" not in (TF / "main.tf").read_text(encoding="utf-8")


def test_cluster_is_zonal_deletable_and_without_open_control_plane():
    main = (TF / "main.tf").read_text(encoding="utf-8")
    cluster = block(main, 'resource "google_container_cluster" "this"')
    assert re.search(r"location\s*=\s*var\.zone", cluster)
    assert re.search(r"deletion_protection\s*=\s*false", cluster)
    assert "master_authorized_networks_config" in cluster
    variables = (TF / "variables.tf").read_text(encoding="utf-8")
    assert 'c != "0.0.0.0/0"' in variables


def test_budget_alerts_on_gross_cost():
    budget = (TF / "budget.tf").read_text(encoding="utf-8")
    # On a Free Trial the net cost is zero (paid by the credit): alerts must ignore credits to ever fire.
    assert re.search(r'credit_types_treatment\s*=\s*"EXCLUDE_ALL_CREDITS"', budget)


def test_terraform_uses_local_state_and_ships_only_placeholders():
    for tf in TF.glob("*.tf"):
        assert not re.search(r"^\s*backend\s+\"", tf.read_text(encoding="utf-8"), re.M), tf.name
    example = (TF / "terraform.tfvars.example").read_text(encoding="utf-8")
    assert 'project_id      = "your-project-id"' in example
    assert 'billing_account = "000000-000000-000000"' in example
    assert '["203.0.113.10/32"]' in example  # documentation range (RFC 5737), not a real address
    lock = (TF / ".terraform.lock.hcl").read_text(encoding="utf-8")
    pinned = re.search(r'version\s*=\s*"= ([\d.]+)"', (TF / "versions.tf").read_text(encoding="utf-8")).group(1)
    assert f'version     = "{pinned}"' in lock


# --- Terraform: the budget gates the cluster, the provider bills the project ---------------------------------------


def test_cluster_waits_for_the_budget_and_the_provider_bills_the_project():
    cluster = block((TF / "main.tf").read_text(encoding="utf-8"), 'resource "google_container_cluster" "this"')
    depends = re.search(r"depends_on\s*=\s*\[([^\]]*)\]", cluster).group(1)
    # A budget that cannot be created must stop the apply before any node exists.
    assert "google_billing_budget.test" in depends
    versions = (TF / "versions.tf").read_text(encoding="utf-8")
    # The Billing Budgets API refuses user credentials without a quota project.
    assert re.search(r"user_project_override\s*=\s*true", versions)
    assert re.search(r"billing_project\s*=\s*var\.project_id", versions)


# --- Runbook text --------------------------------------------------------------------------------------------------

README = ROOT / "deploy/README.md"
GCLOUD_COMMAND = re.compile(
    r"gcloud (config|auth|services|compute|billing|container|projects|artifacts|storage)\b[^`\n]*"
)


def test_runbook_gcloud_commands_name_the_configuration_and_the_project():
    text = README.read_text(encoding="utf-8")
    assert "gcloud projects create" not in text  # the project is made in the console, before the login
    assert "gcloud config configurations create milk10k --no-activate" in text
    bad = []
    for match in GCLOUD_COMMAND.finditer(text):
        command = match.group(0)
        if "configurations" in command or "application-default" in command or "configure-docker" in command:
            continue  # configuration management, and the machine-wide ADC / Docker helper
        if command.startswith("gcloud storage cp"):
            continue  # the init container's own command inside the chart, not the operator's
        project_scoped = match.group(1) in {"services", "compute", "container", "artifacts", "storage"}
        if "--configuration=milk10k" not in command or (project_scoped and "--project" not in command):
            bad.append(command)
    assert not bad, bad


def test_runbook_quota_commands_are_copy_pastable_and_state_the_measured_values():
    text = README.read_text(encoding="utf-8")
    # A single pipe in a code block, not the escaped form that only a markdown table needs.
    assert '| grep -E "^(METRIC|CPUS|SSD_TOTAL_GB|IN_USE_ADDRESSES) "' in text
    assert '| grep -E "^(METRIC|CPUS_ALL_REGIONS) "' in text
    for measured in (
        "| `CPUS` (us-central1) | 32 |",
        "| `CPUS_ALL_REGIONS` (total) | 12 |",
        "| `SSD_TOTAL_GB` | 250 |",
    ):
        assert measured in text
    assert "8 vCPU per region" not in text


def test_no_file_still_calls_8_vcpu_the_likely_quota():
    for path in (README, TF / "variables.tf", TF / "main.tf", ROOT / "k8s/values-gke.yaml"):
        assert "likely CPU quota" not in path.read_text(encoding="utf-8"), path.name


def test_runbook_covers_ip_change_local_cleanup_and_the_console_budget():
    text = README.read_text(encoding="utf-8")
    for needed in (
        "curl -4",
        "### Your IP changed",
        "--master-authorized-networks=",
        "delete-cluster",
        "delete-user",
        "credHelpers",
        "The console budget stays",
        "gke-cost.png",
        "phone alarm",
        "a **new tag**",
        "minikube stop -p milk10k",
    ):
        assert needed in text, needed
    assert "No open public endpoint" not in text


# --- scripts/gke.sh behaviour with stand-in binaries (no cloud account, nothing is contacted) -----------------------

STUB = """#!/usr/bin/env bash
echo "{name} cfg=${{CLOUDSDK_ACTIVE_CONFIG_NAME:-}} $*" >> "$STUB_LOG"
{body}
"""
STUBS = {
    "kubectl": """case "$*" in
  *"get --raw"*) exit "${KUBECTL_READY_RC:-1}";;
  *"config view"*) printf '%s\\n' "$KUBE_CONTEXTS";;
  *"config current-context"*) echo "$KUBE_CURRENT";;
  *"loadBalancer.ingress"*) echo 203.0.113.7;;
esac
exit 0""",
    "helm": "",
    # Fails (exit 28, a timeout) the first CURL_FAILS times, then answers like the API.
    "curl": """n=$(cat "$STUB_STATE/curl" 2>/dev/null || echo 0); echo $((n + 1)) > "$STUB_STATE/curl"
if [ "$n" -lt "${CURL_FAILS:-0}" ]; then exit 28; fi
echo '{"status":"ok"}'
exit 0""",
    "terraform": """case "$*" in
  *"output -raw"*) if [ -e "$STUB_STATE/destroyed" ]; then exit 1; fi
    case "$*" in *project_id*) echo test-project;; *zone*) echo us-central1-a;; *cluster_name*) echo milk10k;; esac;;
  *destroy*) touch "$STUB_STATE/destroyed"; exit "${TF_DESTROY_RC:-0}";;
esac
exit 0""",
    "gcloud": """case "$*" in
  *"projects describe"*) echo ACTIVE;;
  *"forwarding-rules list"*) if [ -n "${GCLOUD_LIST_FAIL:-}" ]; then exit 1; fi;;
  # Like the real gcloud: a note on stderr even when the list is empty; an item only on stdout.
  *"repositories list"*) echo "Listing items under project test-project, location us-central1." >&2
    if [ -n "${GCLOUD_REGISTRY_ITEM:-}" ]; then
      echo "projects/test-project/locations/us-central1/repositories/milk10k"
    fi;;
esac
exit 0""",
}


@pytest.fixture
def sandbox(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, body in STUBS.items():
        path = bin_dir / name
        path.write_text(STUB.format(name=name, body=body), encoding="utf-8")
        path.chmod(0o755)
    home = tmp_path / "home"
    (home / ".docker").mkdir(parents=True)
    docker = home / ".docker/config.json"
    docker.write_text(
        '{"auths": {}, "credHelpers": {"us-central1-docker.pkg.dev": "gcloud", "other.example": "pass"}}',
        encoding="utf-8",
    )
    docker.chmod(0o600)
    (tmp_path / "state").mkdir()
    env = {k: v for k, v in os.environ.items() if not k.startswith(("GKE_", "CLOUDSDK_", "DOCKER_", "XDG_"))}
    env.update(
        PATH=f"{bin_dir}:{env['PATH']}",
        HOME=str(home),
        STUB_LOG=str(tmp_path / "calls.log"),
        STUB_STATE=str(tmp_path / "state"),
        GKE_WAIT_STEP="0",
        CLOUDSDK_ACTIVE_CONFIG_NAME="default",  # must be overridden by the script
        # One row per kube context: name, cluster, user. Deliberately not in gcloud's gke_<project>_... naming.
        KUBE_CONTEXTS="milk10k-gke cluster-a user-a\nminikube minikube minikube",
        KUBE_CURRENT="whatever-gcloud-named-it",
        # `down` cleans the Jenkins GKE stage's files: never the real ci/secrets/gke of this checkout.
        GKE_CI_DIR=str(tmp_path / "ci-gke"),
        GKE_CI_RENDER_DIR=str(tmp_path / "rendered"),
    )

    def run(*args: str, **extra: str) -> tuple[subprocess.CompletedProcess, list[str]]:
        result = subprocess.run(
            ["bash", str(ROOT / "scripts/gke.sh"), *args],
            capture_output=True, text=True, cwd=ROOT, env={**env, **extra}, timeout=120,
        )  # fmt: skip
        log = Path(env["STUB_LOG"])
        return result, (log.read_text(encoding="utf-8").splitlines() if log.exists() else [])

    run.docker = docker
    run.backups = home / ".local/state/milk10k"
    return run


def test_down_with_an_unreachable_cluster_skips_helm_but_still_destroys_and_checks(sandbox):
    result, calls = sandbox("down", KUBECTL_READY_RC="1")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "NOT uninstalled" in result.stdout
    assert not [c for c in calls if c.startswith("helm ")]
    destroy = next(i for i, c in enumerate(calls) if c.startswith("terraform") and " destroy" in c)
    check = next(i for i, c in enumerate(calls) if "projects describe" in c)
    assert destroy < check  # the leftover check runs after the destroy, and knows the project without the state
    assert "leftovers in project test-project" in result.stdout


def test_down_with_a_reachable_cluster_uninstalls_both_releases_through_the_gke_context(sandbox):
    result, calls = sandbox("down", KUBECTL_READY_RC="0")
    assert result.returncode == 0, result.stdout + result.stderr
    helm = [c for c in calls if c.startswith("helm ")]
    assert any("uninstall milk10k-api" in c for c in helm) and any("uninstall kps" in c for c in helm)
    assert all("--kube-context milk10k-gke" in c for c in helm)


def test_down_still_runs_the_leftover_check_when_destroy_fails(sandbox):
    result, calls = sandbox("down", KUBECTL_READY_RC="1", TF_DESTROY_RC="1")
    assert result.returncode != 0
    assert "leftovers in project test-project" in result.stdout
    assert "teardown not complete" in result.stderr


def test_down_does_not_read_an_unlistable_forwarding_rule_list_as_empty(sandbox):
    result, _ = sandbox("down", KUBECTL_READY_RC="0", GCLOUD_LIST_FAIL="1")
    assert "could not list the forwarding rules" in result.stdout
    assert "a forwarding rule may remain" in result.stdout
    assert result.returncode != 0  # the leftover check could not list either: nothing is proven


def kube_deletions(calls):
    return [c.split(" config ", 1)[1] for c in calls if " config delete-" in c]


def test_down_removes_the_kube_entries_named_by_the_context_not_by_a_convention(sandbox):
    result, calls = sandbox("down", KUBECTL_READY_RC="1")
    assert result.returncode == 0, result.stdout + result.stderr
    assert kube_deletions(calls) == ["delete-context milk10k-gke", "delete-cluster cluster-a", "delete-user user-a"]


def test_down_keeps_a_cluster_or_user_entry_that_another_context_still_uses(sandbox):
    shared = "milk10k-gke cluster-a user-a\nother cluster-a user-b\nanother cluster-c user-a"
    result, calls = sandbox("down", KUBECTL_READY_RC="1", KUBE_CONTEXTS=shared)
    assert result.returncode == 0, result.stdout + result.stderr
    assert kube_deletions(calls) == ["delete-context milk10k-gke"]


def test_down_leaves_the_kubeconfig_alone_when_the_context_is_already_gone(sandbox):
    result, calls = sandbox("down", KUBECTL_READY_RC="1", KUBE_CONTEXTS="minikube minikube minikube")
    assert result.returncode == 0, result.stdout + result.stderr
    assert kube_deletions(calls) == []
    assert "context not found" in result.stdout


def test_credentials_renames_whatever_context_gcloud_made_current(sandbox):
    result, calls = sandbox("credentials", KUBE_CURRENT="gke_some-project_us-central1-a_milk10k")
    assert result.returncode == 0, result.stdout + result.stderr
    assert any(c.endswith("config rename-context gke_some-project_us-central1-a_milk10k milk10k-gke") for c in calls)


HOST = "us-central1-docker.pkg.dev"
OTHER = {"auths": {"registry.example": {}}, "credsStore": "desktop"}


@pytest.mark.parametrize(
    "original",
    [
        # the entry is the last key of credHelpers, which is the last key of the file (a line delete leaves a comma)
        {**OTHER, "credHelpers": {"other.example": "pass", HOST: "gcloud"}},
        # the entry is the first of several
        {"credHelpers": {HOST: "gcloud", "other.example": "pass"}, **OTHER},
        # the only entry of credHelpers, with other keys around it
        {**OTHER, "credHelpers": {HOST: "gcloud"}},
        # the only key in the file
        {"credHelpers": {HOST: "gcloud"}},
    ],
    ids=["last-key", "first-key", "only-helper", "only-key-in-file"],
)
def test_down_rewrites_the_docker_config_as_valid_json_with_a_backup(sandbox, original):
    raw = json.dumps(original, indent=2) + "\n"
    sandbox.docker.write_text(raw, encoding="utf-8")
    sandbox.docker.chmod(0o600)
    result, _ = sandbox("down", KUBECTL_READY_RC="1")
    assert result.returncode == 0, result.stdout + result.stderr
    kept = json.loads(sandbox.docker.read_text(encoding="utf-8"))  # still valid JSON
    expected = {k: v for k, v in original.items() if k != "credHelpers"}
    helpers = {k: v for k, v in original.get("credHelpers", {}).items() if k != HOST}
    if helpers:
        expected["credHelpers"] = helpers
    assert kept == expected
    assert list(kept) == [k for k in original if k in expected]  # the order of the other keys is kept
    assert sandbox.docker.stat().st_mode & 0o777 == 0o600
    backups = list(sandbox.backups.glob("docker-config.json.*"))
    assert len(backups) == 1 and backups[0].read_text(encoding="utf-8") == raw  # the original, byte for byte
    assert backups[0].stat().st_mode & 0o777 == 0o600
    assert ROOT not in backups[0].parents  # outside the repository
    assert sandbox.backups.stat().st_mode & 0o777 == 0o700


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ('{"credHelpers": {"other.example": "pass"}}', "not present"),
        ("{not json", "not valid JSON"),
    ],
    ids=["no-entry", "invalid-json"],
)
def test_down_leaves_a_docker_config_it_cannot_change_untouched_and_makes_no_backup(sandbox, text, message):
    sandbox.docker.write_text(text, encoding="utf-8")
    result, _ = sandbox("down", KUBECTL_READY_RC="1")
    assert result.returncode == 0, result.stdout + result.stderr
    assert sandbox.docker.read_text(encoding="utf-8") == text
    assert message in result.stdout
    assert not sandbox.backups.exists()


def test_every_gcloud_call_runs_in_the_milk10k_configuration_with_an_explicit_project(sandbox):
    for command in (("leftovers",), ("registry-login",)):
        result, calls = sandbox(*command, GKE_PROJECT="test-project")
        assert result.returncode == 0, result.stdout + result.stderr
        gcloud = [c for c in calls if c.startswith("gcloud ")]
        assert gcloud
        for call in gcloud:
            assert " cfg=milk10k " in call, call  # even though the caller's environment named another one
            if "projects describe" in call:
                assert "projects describe test-project" in call
            elif "configure-docker" not in call:
                assert "--project test-project" in call, call


def test_expose_retries_health_while_the_load_balancer_warms_up(sandbox):
    result, calls = sandbox("expose", "198.51.100.4/32", CURL_FAILS="2")
    assert result.returncode == 0, result.stdout + result.stderr
    assert len([c for c in calls if c.startswith("curl ")]) == 3
    assert '{"status":"ok"}' in result.stdout and "does not answer yet" in result.stdout
    assert "198.51.100.4" not in result.stdout + result.stderr  # the source range never reaches a screenshot


def test_expose_gives_up_after_the_health_wait_and_says_how_to_remove_the_load_balancer(sandbox):
    result, calls = sandbox("expose", "198.51.100.4/32", CURL_FAILS="99", GKE_HEALTH_WAIT="0")
    assert result.returncode != 0
    assert len([c for c in calls if c.startswith("curl ")]) == 1
    assert "did not answer" in result.stderr and "make gke-unexpose" in result.stderr


def test_leftovers_does_not_count_gcloud_notes_on_stderr_as_items(sandbox):
    result, _ = sandbox("leftovers")
    assert result.returncode == 0, result.stdout + result.stderr
    assert re.search(r"registries \(us-central1\)\s+0\n", result.stdout)
    assert "Listing items" not in result.stdout


def test_leftovers_counts_a_real_registry_and_fails(sandbox):
    result, _ = sandbox("leftovers", GCLOUD_REGISTRY_ITEM="1")
    assert result.returncode != 0
    assert re.search(r"registries \(us-central1\)\s+1\n", result.stdout)
    assert "repositories/milk10k" in result.stdout and "resources left" in result.stderr


def test_leftovers_still_reports_a_failed_list_as_an_error_with_its_message(sandbox):
    result, _ = sandbox("leftovers", GCLOUD_LIST_FAIL="1")
    assert result.returncode != 0
    assert re.search(r"forwarding rules\s+ERROR \(could not list\)", result.stdout)
    assert "some lists failed" in result.stderr


def test_down_removes_the_ci_token_and_static_values_first(sandbox, tmp_path):
    ci_dir = tmp_path / "ci-gke"
    ci_dir.mkdir(mode=0o700)
    for name in ("token", "minted_at", "project", "endpoint", "ca", "image_repo", "model_bucket"):
        (ci_dir / name).write_text("x", encoding="utf-8")
    result, calls = sandbox("down", KUBECTL_READY_RC="1")
    assert result.returncode == 0, result.stdout + result.stderr
    assert ci_dir.is_dir() and not any(ci_dir.iterdir())
    assert "CI token and static values removed" in result.stdout
    assert result.stdout.index("CI token and static values removed") < result.stdout.index("NOT uninstalled")
