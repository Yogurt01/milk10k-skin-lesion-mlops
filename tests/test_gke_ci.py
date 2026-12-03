"""Jenkins GKE stage, host side and cloud identity (deploy/README.md), checked offline.

- Terraform: the CI service account, exactly three IAM bindings, no key, the token creator only on that account.
- RBAC: the Role of k8s/ci-rbac-gke.yaml.tmpl covers every kind the chart renders with k8s/values-gke.yaml.
- scripts/gke.sh ci-*: with stand-in gcloud, kubectl, docker, curl and terraform. A fake token, project, e-mail and
  IP must never reach stdout or stderr (also with SHELLOPTS=xtrace), and the token never appears as an argument of
  any process (each stand-in logs its arguments).
Nothing here talks to Google Cloud or to a cluster.
"""

import os
import re
import shutil
import subprocess
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
TF = ROOT / "deploy/terraform"
TEMPLATE = ROOT / "k8s/ci-rbac-gke.yaml.tmpl"
CHART = ROOT / "k8s/milk10k-api"
SCRIPT = ROOT / "scripts/gke.sh"

FAKE_PROJECT = "fake-proj-4242"
FAKE_SA = f"milk10k-ci@{FAKE_PROJECT}.iam.gserviceaccount.com"
FAKE_TOKEN = "ya29.FAKE-TOKEN-7f3c9a"
FAKE_IP = "198.51.100.77"
FAKE_CA = "RkFLRS1DQS1EQVRB"
FAKE_REPO = f"us-central1-docker.pkg.dev/{FAKE_PROJECT}/milk10k/milk10k-api"
FAKE_BUCKET = f"{FAKE_PROJECT}-milk10k-model"
NEVER_SHOWN = (FAKE_PROJECT, FAKE_SA, FAKE_TOKEN, FAKE_IP)
FULL = {"get", "list", "watch", "create", "update", "patch", "delete"}

# --- Terraform -------------------------------------------------------------------------------------------------------


def tf_text() -> str:
    return "\n".join(p.read_text(encoding="utf-8") for p in sorted(TF.glob("*.tf")))


def resources(text: str) -> list[tuple[str, str, str]]:
    """(type, name, body) of every top-level resource block."""
    return [m.groups() for m in re.finditer(r'^resource "([^"]+)" "([^"]+)" \{\n(.*?)^\}', text, re.M | re.S)]


def test_no_service_account_key_anywhere():
    assert not re.search(r'^\s*(resource|data)\s+"google_service_account_key"', tf_text(), re.M)
    for path in ROOT.glob("deploy/**/*"):
        if path.is_file() and path.suffix in {".tf", ".md", ".example"}:
            assert "keys create" not in path.read_text(encoding="utf-8"), path


def test_ci_service_account_has_exactly_three_bindings():
    found = [(kind, re.search(r'role\s*=\s*"([^"]+)"', body).group(1))
             for kind, _, body in resources(tf_text())
             if kind.endswith("_iam_member") and "google_service_account.ci." in body]  # fmt: skip
    assert sorted(found) == sorted([
        ("google_artifact_registry_repository_iam_member", "roles/artifactregistry.writer"),
        ("google_project_iam_member", "roles/container.clusterViewer"),
        ("google_service_account_iam_member", "roles/iam.serviceAccountTokenCreator"),
    ])  # fmt: skip
    # The CI identity never reads the model bucket: the Pods do, through their own Workload Identity.
    assert not [b for k, _, b in resources(tf_text()) if k.startswith("google_storage") and "service_account.ci" in b]


def test_token_creator_is_bound_only_on_the_ci_service_account_to_the_variable():
    blocks = [(k, b) for k, _, b in resources(tf_text()) if "serviceAccountTokenCreator" in b]
    assert len(blocks) == 1
    kind, body = blocks[0]
    assert kind == "google_service_account_iam_member"
    assert re.search(r"service_account_id\s*=\s*google_service_account\.ci\.name", body)
    assert re.search(r'member\s*=\s*"user:\$\{var\.ci_token_creator\}"', body)


def test_ci_token_creator_variable_has_no_default_and_a_validation():
    text = (TF / "variables.tf").read_text(encoding="utf-8")
    start = text.index('variable "ci_token_creator" {')
    body = text[start : text.index("\n}\n", start)]
    assert "default" not in body
    assert "validation {" in body and "var.ci_token_creator" in body
    example = (TF / "terraform.tfvars.example").read_text(encoding="utf-8")
    assert re.search(r'^ci_token_creator = "you@example\.com"$', example, re.M)


def test_impersonation_api_is_enabled_and_ci_outputs_hide_the_endpoint():
    main = (TF / "main.tf").read_text(encoding="utf-8")
    assert '"iamcredentials.googleapis.com"' in main and '"iam.googleapis.com"' in main
    ci = (TF / "ci.tf").read_text(encoding="utf-8")
    assert "depends_on = [google_project_service.apis]" in ci
    outputs = (TF / "outputs.tf").read_text(encoding="utf-8")
    for name in ("ci_endpoint", "ci_cluster_ca"):
        start = outputs.index(f'output "{name}" {{')
        assert "sensitive   = true" in outputs[start : outputs.index("\n}\n", start)], name


# --- RBAC against the chart --------------------------------------------------------------------------------------

# Every kind the chart can render with values-gke.yaml → (API group, resource). A kind that is not listed here fails
# the test: add it to this table and a matching rule to the Role.
KIND_TO_RESOURCE = {
    "Deployment": ("apps", "deployments"),
    "Service": ("", "services"),
    "ServiceAccount": ("", "serviceaccounts"),
    "ServiceMonitor": ("monitoring.coreos.com", "servicemonitors"),
}


def role_grants() -> dict[tuple[str, str], set[str]]:
    """(group, resource) → verbs, read from the Role document of the template (flow-style lists, as written)."""
    role = TEMPLATE.read_text(encoding="utf-8").split("\n---\n")[0]
    assert "kind: Role\n" in role
    grants: dict[tuple[str, str], set[str]] = {}

    def items(flow: str) -> list[str]:
        return [x.strip().strip('"') for x in flow.split(",")] if flow.strip() else []

    rules = re.findall(r"- apiGroups: \[(.*?)\]\n\s+resources: \[(.*?)\]\n\s+verbs: \[(.*?)\]", role)
    assert len(rules) >= 6, "the Role's rules could not be read (keep the flow-style lists)"
    for groups, res, verbs in rules:
        for group in items(groups) or [""]:
            for r in items(res):
                grants.setdefault((group, r), set()).update(items(verbs))
    return grants


@pytest.mark.skipif(shutil.which("helm") is None, reason="helm not installed")
def test_role_covers_every_kind_the_gke_chart_renders():
    sets = ["--set", "image.tag=1-abcdef0", "--set", f"image.repository={FAKE_REPO}",
            "--set", f"model.gcs.bucket={FAKE_BUCKET}"]  # fmt: skip
    kinds: set[str] = set()
    lb = ["--set", "service.type=LoadBalancer", "--set", "service.loadBalancerSourceRanges[0]=203.0.113.9/32"]
    for extra in ([], lb):
        cmd = ["helm", "template", "milk10k-api", str(CHART), "-n", "milk10k", "-f", str(ROOT / "k8s/values-gke.yaml"),
               "--api-versions", "monitoring.coreos.com/v1/ServiceMonitor", *sets, *extra]  # fmt: skip
        out = subprocess.run(cmd, capture_output=True, text=True, cwd=ROOT, check=True).stdout
        kinds |= set(re.findall(r"^kind: (\w+)$", out, re.M))
    assert {"Deployment", "Service", "ServiceAccount", "ServiceMonitor"} <= kinds
    grants = role_grants()
    for kind in sorted(kinds):
        assert kind in KIND_TO_RESOURCE, f"the chart renders {kind}: add it to KIND_TO_RESOURCE and to the Role"
        assert FULL <= grants.get(KIND_TO_RESOURCE[kind], set()), f"the Role lacks verbs for {kind}"
    assert FULL <= grants.get(("", "secrets"), set())  # Helm's release history
    assert "create" in grants.get(("", "pods/portforward"), set())  # smoke and parity through a port-forward


def test_role_stays_in_one_namespace_without_wildcards_or_pod_creation():
    text = TEMPLATE.read_text(encoding="utf-8")
    assert "ClusterRole" not in text and '"*"' not in text
    assert set(re.findall(r"^  namespace: (\S+)$", text, re.M)) == {"milk10k"}
    grants = role_grants()
    assert "create" not in grants.get(("", "pods"), set())
    assert ("", "pods/exec") not in grants
    # Only the placeholder: the real subject contains the project ID and is rendered at run time.
    assert re.search(r"^    name: <ci-service-account-email>$", text, re.M)
    assert "@" not in text


@pytest.mark.skipif(shutil.which("kubeconform") is None, reason="kubeconform not installed")
def test_rendered_template_is_valid_kubernetes(tmp_path):
    rendered = tmp_path / "ci-rbac-gke.yaml"
    rendered.write_text(TEMPLATE.read_text(encoding="utf-8").replace("<ci-service-account-email>", FAKE_SA), "utf-8")
    result = subprocess.run(
        ["kubeconform", "-strict", "-summary", "-kubernetes-version", "1.34.12", str(rendered)],
        capture_output=True, text=True,
    )  # fmt: skip
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Valid: 2" in result.stdout


def test_ci_files_and_rendered_rbac_are_gitignored():
    secrets = [f"ci/secrets/gke/{name}" for name in ("token", "minted_at", "project")]
    paths = (*secrets, "k8s/rendered/ci-rbac-gke.yaml")
    for path in paths:
        assert subprocess.run(["git", "check-ignore", "-q", path], cwd=ROOT).returncode == 0, path


def test_ci_make_recipes_are_silent():
    text = (ROOT / "Makefile").read_text(encoding="utf-8")
    for target in ("gke-ci-static", "gke-ci-token", "gke-ci-token-clean", "gke-ci-rbac", "gke-ci-preflight"):
        recipe = re.search(rf"^{target}:.*\n((?:\t.*\n)+)", text, re.M)
        assert recipe, target
        assert all(line.startswith("\t@") for line in recipe.group(1).splitlines()), target


# --- scripts/gke.sh ci-* with stand-in binaries ---------------------------------------------------------------------

STUB = """#!/usr/bin/env bash
{{ set +x; }} 2>/dev/null
echo "{name} $*" >> "$STUB_LOG"
{body}
"""
STUBS = {
    "terraform": """case "$*" in
  *"output -raw project_id"*) echo "$FAKE_PROJECT";;
  *"output -raw image_repository"*) echo "$FAKE_REPO";;
  *"output -raw model_bucket"*) echo "$FAKE_BUCKET";;
  *"output -raw ci_endpoint"*) echo "$FAKE_IP";;
  *"output -raw ci_cluster_ca"*) echo "$FAKE_CA";;
  *"output -raw ci_service_account"*) if [ -n "${TF_NO_SA:-}" ]; then exit 1; fi; echo "$FAKE_SA";;
  *"output -raw"*) exit 1;;
esac
exit 0""",
    "gcloud": """case "$*" in
  *print-access-token*)
    echo "WARNING: This command is using service account impersonation. API calls run as [$FAKE_SA]." >&2
    if [ -n "${GCLOUD_MINT_FAIL:-}" ]; then
      echo "ERROR: PERMISSION_DENIED: iam.serviceAccounts.getAccessToken denied on [$FAKE_SA] in $FAKE_PROJECT" >&2
      exit 1
    fi
    echo "$FAKE_TOKEN";;
esac
exit 0""",
    "curl": """out=""; prev=""
for a in "$@"; do if [ "$prev" = "-o" ]; then out="$a"; fi; prev="$a"; done
case "$*" in
  *tokeninfo*)
    if [ -n "${TOKENINFO_DOWN:-}" ]; then printf '000'; exit 7; fi
    case "$*" in *"access_token@"*) ;; *) echo "token not read from a file" >&2; exit 96;; esac
    printf '{"email": "%s", "expires_in": "3599"}' "${TOKENINFO_EMAIL:-$FAKE_SA}" > "$out"
    printf '%s' "${TOKENINFO_CODE:-200}";;
esac
exit 0""",
    "kubectl": """case "$*" in
  *"auth can-i"*)
    # Like the real kubectl: "pods/portforward" is TYPE/NAME (a pod named portforward); a subresource needs
    # --subresource. The answer is for "verb resource[/subresource] namespace".
    verb=""; res=""; ns="-"; sub=""; prev=""; after=0
    for a in "$@"; do
      case "$a" in --subresource=*) sub="${a#--subresource=}";; esac
      if [ "$after" = 1 ] && [ "${a#-}" = "$a" ] && [ "$prev" != "-n" ] && [ "$prev" != "--as" ]; then
        if [ -z "$verb" ]; then verb="$a"; elif [ -z "$res" ]; then res="${a%%/*}"; fi
      fi
      if [ "$a" = "can-i" ]; then after=1; fi
      if [ "$prev" = "-n" ]; then ns="$a"; fi
      prev="$a"
    done
    key="$verb $res${sub:+/$sub} $ns"
    case "$key" in
      "patch deployments milk10k"|"create services milk10k"|"create secrets milk10k"|"create serviceaccounts milk10k"|\\
      "list pods milk10k"|"get pods/log milk10k"|"create pods/portforward milk10k"|\\
      "patch servicemonitors.monitoring.coreos.com milk10k") ans=yes;;
      *) ans=no;;
    esac
    if [ "$key" = "${CANI_FLIP:-}" ]; then if [ "$ans" = yes ]; then ans=no; else ans=yes; fi; fi
    echo "$ans"
    if [ "$ans" = yes ]; then exit 0; else exit 1; fi;;
  *" apply -f "*)
    echo "role.rbac.authorization.k8s.io/ci-gke-deployer created in $FAKE_PROJECT"
    exit 0;;
  *"get crd servicemonitors.monitoring.coreos.com"*)
    if [ -n "${CRD_PRESENT:-}" ]; then exit 0; fi
    echo 'Error from server (NotFound): customresourcedefinitions "servicemonitors.monitoring.coreos.com" not found' >&2
    exit 1;;
  *--kubeconfig*)
    kc=""; prev=""
    for a in "$@"; do if [ "$prev" = "--kubeconfig" ]; then kc="$a"; fi; prev="$a"; done
    mode=$(stat -c %a "$kc")
    if [ "$mode" != 600 ]; then echo "kubeconfig mode $mode" >&2; exit 98; fi
    if grep -qF -- "$FAKE_TOKEN" "$kc" && grep -qF -- "https://$FAKE_IP" "$kc"; then
      echo kubeconfig-ok >> "$STUB_STATE/notes"
    fi
    echo "$kc" >> "$STUB_STATE/kubeconfigs"
    case "$*" in
      *"-n kube-system"*)
        if [ -n "${KUBE_SYSTEM_OK:-}" ]; then echo "pod/kube-dns-1"; exit 0; fi
        echo "Error from server (Forbidden): pods is forbidden: User \\"$FAKE_SA\\" cannot list pods in kube-system" >&2
        exit 1;;
      *"-n milk10k"*)
        n=$(cat "$STUB_STATE/kforbid" 2>/dev/null || echo 0); echo $((n + 1)) > "$STUB_STATE/kforbid"
        if [ "$n" -lt "${KUBECTL_FORBID_FIRST:-0}" ]; then
          echo "Error from server (Forbidden): User \\"$FAKE_SA\\" cannot list pods (https://$FAKE_IP)" >&2
          exit 1
        fi
        echo "pod/milk10k-api-abc"; exit 0;;
    esac;;
esac
exit 0""",
    "docker": """case "$1" in
  login)
    pw="$(cat)"
    if [ "$pw" != "$FAKE_TOKEN" ]; then echo "Error: wrong password" >&2; exit 1; fi
    case "${DOCKER_CONFIG:-}" in ""|"$HOME/.docker") echo "login into the user's Docker config" >&2; exit 97;; esac
    echo login-stdin-ok >> "$STUB_STATE/notes"; echo "Login Succeeded";;
  image)
    if [ "$2" = inspect ] && [ -n "${DOCKER_NO_IMAGE:-}" ]; then exit 1; fi;;
  push)
    n=$(cat "$STUB_STATE/dpush" 2>/dev/null || echo 0); echo $((n + 1)) > "$STUB_STATE/dpush"
    if [ "$n" -lt "${DOCKER_DENY_FIRST:-0}" ]; then
      echo "denied: Permission artifactregistry.repositories.uploadArtifacts denied on projects/$FAKE_PROJECT" >&2
      exit 1
    fi
    echo "The push refers to repository [$2]"; echo "digest: sha256:0123 size: 856";;
esac
exit 0""",
}


class Sandbox:
    def __init__(self, tmp: Path):
        self.bin = tmp / "bin"
        self.bin.mkdir()
        for name, body in STUBS.items():
            path = self.bin / name
            path.write_text(STUB.format(name=name, body=body), encoding="utf-8")
            path.chmod(0o755)
        self.dir = tmp / "secrets" / "gke"
        self.render = tmp / "rendered"
        self.state = tmp / "state"
        self.state.mkdir()
        self.log = tmp / "calls.log"
        home = tmp / "home"
        home.mkdir()
        env = {k: v for k, v in os.environ.items() if not k.startswith(("GKE_", "CLOUDSDK_", "DOCKER_", "SHELLOPTS"))}
        env.update(
            PATH=f"{self.bin}:{env['PATH']}", HOME=str(home), STUB_LOG=str(self.log), STUB_STATE=str(self.state),
            GKE_CI_DIR=str(self.dir), GKE_CI_RENDER_DIR=str(self.render), GKE_RETRY_STEP="0",
            FAKE_PROJECT=FAKE_PROJECT, FAKE_SA=FAKE_SA, FAKE_TOKEN=FAKE_TOKEN, FAKE_IP=FAKE_IP, FAKE_CA=FAKE_CA,
            FAKE_REPO=FAKE_REPO, FAKE_BUCKET=FAKE_BUCKET,
        )  # fmt: skip
        self.env = env

    def run(self, *args: str, xtrace: bool = False, **extra: str) -> subprocess.CompletedProcess:
        env = {**self.env, **extra}
        if xtrace:
            env["SHELLOPTS"] = "xtrace"  # bash enables every option listed here at startup
        cmd = ["bash", str(SCRIPT), *args]
        return subprocess.run(cmd, capture_output=True, text=True, cwd=ROOT, env=env, timeout=60)

    def calls(self) -> str:
        return self.log.read_text(encoding="utf-8") if self.log.exists() else ""

    def notes(self) -> str:
        path = self.state / "notes"
        return path.read_text(encoding="utf-8") if path.exists() else ""


@pytest.fixture
def box(tmp_path):
    return Sandbox(tmp_path)


def assert_nothing_shown(box: Sandbox, result: subprocess.CompletedProcess) -> None:
    shown = result.stdout + result.stderr
    for secret in NEVER_SHOWN:
        assert secret not in shown, f"{secret!r} reached the output:\n{shown}"
    assert not re.search(r"^\+", result.stderr, re.M), "a command trace reached stderr"
    assert FAKE_TOKEN not in box.calls(), "the token was the argument of a process"


def mode(path: Path) -> int:
    return path.stat().st_mode & 0o777


@pytest.mark.parametrize("xtrace", [False, True])
def test_ci_static_writes_the_five_values_privately_and_prints_none(box, xtrace):
    result = box.run("ci-static", xtrace=xtrace)
    assert result.returncode == 0, result.stdout + result.stderr
    assert_nothing_shown(box, result)
    assert mode(box.dir) == 0o700
    expected = {"project": FAKE_PROJECT, "endpoint": FAKE_IP, "ca": FAKE_CA,
                "image_repo": FAKE_REPO, "model_bucket": FAKE_BUCKET}  # fmt: skip
    for name, value in expected.items():
        assert (box.dir / name).read_text(encoding="utf-8") == value
        assert mode(box.dir / name) == 0o600, name


@pytest.mark.parametrize("xtrace", [False, True])
def test_ci_token_writes_token_and_minted_at_privately_and_prints_one_line(box, xtrace):
    assert box.run("ci-static").returncode == 0
    before = int(time.time())
    result = box.run("ci-token", xtrace=xtrace)
    assert result.returncode == 0, result.stdout + result.stderr
    assert_nothing_shown(box, result)
    assert re.fullmatch(r"gke: CI token written, expires \d\d:\d\d UTC, identity checked\n", result.stdout)
    assert (box.dir / "token").read_text(encoding="utf-8") == FAKE_TOKEN
    minted = int((box.dir / "minted_at").read_text(encoding="utf-8"))
    assert before - 1 <= minted <= int(time.time()) + 1
    assert mode(box.dir) == 0o700 and mode(box.dir / "token") == 0o600 and mode(box.dir / "minted_at") == 0o600
    assert "--impersonate-service-account" in box.calls() and "--lifetime" not in box.calls()


def test_ci_token_overwrites_in_place(box):
    box.run("ci-static")
    box.run("ci-token")
    inode = (box.dir / "token").stat().st_ino
    assert box.run("ci-token").returncode == 0
    assert (box.dir / "token").stat().st_ino == inode  # a bind mount keeps seeing the same file


def test_ci_token_needs_the_static_values_first(box):
    result = box.run("ci-token")
    assert result.returncode != 0 and "make gke-ci-static first" in result.stderr
    assert not (box.dir / "token").exists()


def test_ci_token_only_warns_when_tokeninfo_is_unreachable(box):
    box.run("ci-static")
    result = box.run("ci-token", TOKENINFO_DOWN="1")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "identity NOT checked (tokeninfo unreachable)" in result.stdout
    assert (box.dir / "token").exists()


@pytest.mark.parametrize("extra", [{"TOKENINFO_EMAIL": "someone@example.com"}, {"TOKENINFO_CODE": "400"}])
def test_ci_token_removes_a_token_of_another_identity_or_a_rejected_one(box, extra):
    box.run("ci-static")
    result = box.run("ci-token", **extra)
    assert result.returncode != 0
    assert_nothing_shown(box, result)
    assert not (box.dir / "token").exists() and not (box.dir / "minted_at").exists()


def test_ci_token_mint_failure_shows_gcloud_error_masked(box):
    box.run("ci-static")
    result = box.run("ci-token", GCLOUD_MINT_FAIL="1")
    assert result.returncode != 0
    assert_nothing_shown(box, result)
    assert "PERMISSION_DENIED" in result.stderr and "<email>" in result.stderr and "<project>" in result.stderr


def test_ci_token_clean_is_idempotent_and_keeps_static_values_unless_asked(box):
    box.run("ci-static")
    box.run("ci-token")
    for _ in range(2):
        result = box.run("ci-token-clean")
        assert result.returncode == 0, result.stderr
        assert not (box.dir / "token").exists() and not (box.dir / "minted_at").exists()
        assert (box.dir / "project").exists()
    for _ in range(2):
        result = box.run("ci-token-clean", "--all")
        assert result.returncode == 0, result.stderr
        # The directory stays, empty and private: Docker would create a missing bind-mount source as root.
        assert box.dir.is_dir() and not any(box.dir.iterdir()) and mode(box.dir) == 0o700
    assert_nothing_shown(box, result)


@pytest.mark.parametrize("xtrace", [False, True])
def test_ci_rbac_renders_into_the_ignored_dir_applies_and_checks(box, xtrace):
    result = box.run("ci-rbac", xtrace=xtrace)
    assert result.returncode == 0, result.stdout + result.stderr
    assert_nothing_shown(box, result)
    rendered = box.render / "ci-rbac-gke.yaml"
    assert FAKE_SA in rendered.read_text(encoding="utf-8") and "<ci-service-account-email>" not in rendered.read_text()
    assert mode(rendered) == 0o600
    assert len(re.findall(r"^  can-i ", result.stdout, re.M)) == 14
    assert "kubectl --context milk10k-gke apply -f" in box.calls()
    # Without the monitoring stack there is no ServiceMonitor CRD: that check is skipped and says so.
    skipped = r"^  can-i patch servicemonitors\.monitoring\.coreos\.com in milk10k +skipped: no ServiceMonitor CRD$"
    assert re.search(skipped, result.stdout, re.M)
    assert result.stdout.rstrip().splitlines()[-1] == "gke: can-i: 13 of 13 checks matched the plan, 1 skipped"
    # Subresources go through --subresource (pods/portforward would mean "a pod named portforward").
    assert "auth can-i create pods --subresource=portforward -n milk10k" in box.calls()
    assert "auth can-i get pods --subresource=log -n milk10k" in box.calls()
    assert "pods/portforward" not in box.calls() and "pods/log" not in box.calls()


def test_ci_rbac_checks_the_servicemonitor_when_its_crd_exists(box):
    result = box.run("ci-rbac", CRD_PRESENT="1")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "skipped" not in result.stdout.replace("0 skipped", "")
    assert re.search(r"^  can-i patch servicemonitors\.monitoring\.coreos\.com in milk10k +yes \(expected yes\)$",
                     result.stdout, re.M)  # fmt: skip
    assert result.stdout.rstrip().splitlines()[-1] == "gke: can-i: 14 of 14 checks matched the plan, 0 skipped"


def test_ci_rbac_fails_when_a_right_differs_from_the_plan(box):
    result = box.run("ci-rbac", CANI_FLIP="list pods kube-system")
    assert result.returncode != 0 and "differ from the plan" in result.stderr
    assert "12 of 13 checks matched, 1 skipped" in result.stderr
    assert_nothing_shown(box, result)


def ready_token(box: Sandbox, age: int = 0) -> None:
    assert box.run("ci-static").returncode == 0
    assert box.run("ci-token").returncode == 0
    (box.dir / "minted_at").write_text(str(int(time.time()) - age), encoding="utf-8")


@pytest.mark.parametrize("xtrace", [False, True])
def test_ci_preflight_retries_while_access_propagates_then_passes(box, xtrace):
    ready_token(box)
    result = box.run("ci-preflight", "1-abcdef0", xtrace=xtrace, KUBECTL_FORBID_FIRST="2", DOCKER_DENY_FIRST="1")
    assert result.returncode == 0, result.stdout + result.stderr
    assert_nothing_shown(box, result)
    assert "CI preflight passed with the real token" in result.stdout and "(3 retries" in result.stdout
    assert "kubeconfig-ok" in box.notes() and "login-stdin-ok" in box.notes()
    assert "--token" not in box.calls()
    for kubeconfig in (box.state / "kubeconfigs").read_text(encoding="utf-8").split():
        assert not Path(kubeconfig).exists(), "the temporary kubeconfig was left behind"
    assert re.search(rf"docker push {re.escape(FAKE_REPO)}:preflight-\d{{8}}T\d{{6}}Z", box.calls())


def test_ci_preflight_fails_when_kube_system_is_readable(box):
    ready_token(box)
    result = box.run("ci-preflight", "1-abcdef0", KUBE_SYSTEM_OK="1")
    assert result.returncode != 0 and "too much access" in result.stderr
    assert "docker push" not in box.calls()


def test_ci_preflight_gives_up_when_access_never_comes(box):
    ready_token(box)
    result = box.run("ci-preflight", "1-abcdef0", KUBECTL_FORBID_FIRST="99")
    assert result.returncode != 0 and "still refused" in result.stderr
    assert_nothing_shown(box, result)


def test_ci_preflight_refuses_an_old_or_missing_token(box):
    ready_token(box, age=3300)
    result = box.run("ci-preflight", "1-abcdef0")
    assert result.returncode != 0 and "make gke-ci-token" in result.stderr
    box.run("ci-token-clean")
    result = box.run("ci-preflight", "1-abcdef0")
    assert result.returncode != 0 and "missing" in result.stderr
    assert "kubectl" not in box.calls().split("ci-preflight")[-1]


def test_push_removes_the_local_registry_tag_and_keeps_the_local_image(box):
    result = box.run("push", "1-abcdef0")
    assert result.returncode == 0, result.stdout + result.stderr
    calls = box.calls().splitlines()
    push = calls.index(f"docker push {FAKE_REPO}:1-abcdef0")
    untag = calls.index(f"docker image rm {FAKE_REPO}:1-abcdef0")
    assert calls.index(f"docker tag milk10k-api:1-abcdef0 {FAKE_REPO}:1-abcdef0") < push < untag
    assert not [c for c in calls if c.startswith("docker image rm milk10k-api:")]  # the local image stays
