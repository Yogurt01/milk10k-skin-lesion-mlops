"""Jenkins stage "Terraform" (Jenkinsfile, scripts/ci_tf_check.sh, ci/jenkins/Dockerfile), checked offline.

- The pipeline text: the stage sits after Test and before Build, has its own timeout, runs the script, turns exit 3
  into UNSTABLE and any other failure into a red build, binds no credential; the other stages keep their order.
- The script with stand-in terraform, tflint, curl and git (each logs its arguments): one test per branch (pass, fmt,
  validate, tflint finding, lock file, tool missing, no network, workspace changed), caches outside the workspace,
  never plan or apply.
Nothing here downloads anything or talks to a cloud.
"""

import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
JENKINSFILE = (ROOT / "Jenkinsfile").read_text(encoding="utf-8")
DOCKERFILE = (ROOT / "ci/jenkins/Dockerfile").read_text(encoding="utf-8")
SCRIPT = ROOT / "scripts/ci_tf_check.sh"


def stage(name: str) -> str:
    start = JENKINSFILE.index(f"        stage('{name}') {{")
    nxt = re.search(r"^        stage\('", JENKINSFILE[start + 1 :], re.M)
    end = start + 1 + nxt.start() if nxt else JENKINSFILE.index("\n    post {", start)
    return JENKINSFILE[start:end]


def code_lines(text: str) -> str:
    return "\n".join(line for line in text.splitlines() if not line.lstrip().startswith(("#", "//")))


# --- the pipeline and the image ------------------------------------------------------------------------------------


def test_stage_order_has_terraform_between_test_and_build_and_nothing_else_moved():
    top = re.findall(r"^        stage\('([^']+)'\)", JENKINSFILE, re.M)
    assert top == ["Setup", "Test", "Terraform", "Build", "Deploy", "Smoke", "Parity", "Kubernetes", "GKE deploy"]
    assert re.findall(r"^                stage\('([^']+)'\)", JENKINSFILE, re.M) == ["Unit tests", "Lint", "Hygiene"]


def test_terraform_stage_has_a_timeout_and_maps_the_exit_codes():
    text = stage("Terraform")
    assert "options { timeout(time: 5, unit: 'MINUTES') }" in text
    assert "def rc = sh(returnStatus: true, script: 'scripts/ci_tf_check.sh')" in text
    assert re.search(r"if \(rc == 3\) \{\s*unstable\(", text)
    assert re.search(r"\} else if \(rc != 0\) \{\s*error\(", text)


def test_terraform_stage_and_script_bind_no_credential_and_never_plan_or_apply():
    text = code_lines(stage("Terraform"))
    for word in ("withCredentials", "credentials(", "credentialsId", "GKE_", "GOOGLE_"):
        assert word not in text, word
    script = code_lines(SCRIPT.read_text(encoding="utf-8"))
    assert not re.search(r"\b(plan|apply|destroy|import|refresh)\b", script)
    assert "GOOGLE_" not in script and "gcloud" not in script
    assert "-backend=false" in script and "-lockfile=readonly" in script


def test_gke_stage_is_unchanged_since_the_last_commit():
    head = subprocess.run(["git", "show", "HEAD:Jenkinsfile"], capture_output=True, text=True, cwd=ROOT)
    if head.returncode != 0:
        pytest.skip("no git history here")
    old = head.stdout
    start = old.index("        stage('GKE deploy') {")
    assert old[start : old.index("\n    post {", start)] == stage("GKE deploy")


def test_image_pins_terraform_and_tflint_with_checked_sha256():
    assert re.search(r"^ARG TERRAFORM_VERSION=1\.17\.2$", DOCKERFILE, re.M)
    assert re.search(r"^ARG TERRAFORM_SHA256=[0-9a-f]{64}$", DOCKERFILE, re.M)
    assert re.search(r"^ARG TFLINT_VERSION=v0\.66\.0$", DOCKERFILE, re.M)
    assert re.search(r"^ARG TFLINT_SHA256=[0-9a-f]{64}$", DOCKERFILE, re.M)
    assert 'echo "${TERRAFORM_SHA256}  $tmp/terraform.zip" | sha256sum -c -' in DOCKERFILE
    assert 'echo "${TFLINT_SHA256}  $tmp/tflint.zip" | sha256sum -c -' in DOCKERFILE
    # The same versions as the offline checks on the host (deploy/README.md).
    readme = (ROOT / "deploy/README.md").read_text(encoding="utf-8")
    assert "Terraform 1.17.2" in readme and "tflint 0.66.0" in readme


# --- scripts/ci_tf_check.sh with stand-in binaries -----------------------------------------------------------------

STUB = """#!/usr/bin/env bash
echo "{name} $*" >> "$STUB_LOG"
{body}
"""
STUBS = {
    "terraform": """case "$1" in
  version) echo "Terraform v1.17.2"; exit 0;;
esac
echo "TF_DATA_DIR=$TF_DATA_DIR TF_PLUGIN_CACHE_DIR=$TF_PLUGIN_CACHE_DIR" >> "$STUB_STATE/env"
case "$*" in
  *" fmt "*) if [ "${FMT_RC:-0}" != 0 ]; then echo "main.tf"; fi; exit "${FMT_RC:-0}";;
  *" init "*) if [ "${INIT_RC:-0}" != 0 ]; then echo "Error: Failed to query available provider packages" >&2; fi
             exit "${INIT_RC:-0}";;
  *" validate"*) if [ "${VALIDATE_RC:-0}" != 0 ]; then echo "Error: Unsupported argument" >&2; fi
                 exit "${VALIDATE_RC:-0}";;
esac
exit 0""",
    "tflint": """case "$*" in
  *--version*) echo "TFLint version 0.66.0"; exit 0;;
  *--init*) echo "TFLINT_PLUGIN_DIR=$TFLINT_PLUGIN_DIR" >> "$STUB_STATE/env"; exit "${TFLINT_INIT_RC:-0}";;
esac
if [ "${TFLINT_RC:-0}" != 0 ]; then echo "main.tf:1:1: Warning - terraform_unused_declarations"; fi
exit "${TFLINT_RC:-0}"
""",
    "curl": 'exit "${CURL_RC:-0}"',
    "git": """n=$(cat "$STUB_STATE/git" 2>/dev/null || echo 0); echo $((n + 1)) > "$STUB_STATE/git"
if [ "$n" -ge 1 ] && [ -n "${GIT_CHANGES:-}" ]; then echo "?? deploy/terraform/.terraform/"; fi
exit 0""",
}


class Box:
    def __init__(self, tmp: Path):
        self.bin = tmp / "bin"
        self.bin.mkdir()
        for name, body in STUBS.items():
            path = self.bin / name
            path.write_text(STUB.format(name=name, body=body), encoding="utf-8")
            path.chmod(0o755)
        self.cache = tmp / "cache"
        self.state = tmp / "state"
        self.state.mkdir()
        self.log = tmp / "calls.log"
        # Only the stand-ins and the system tools: the host's own terraform and tflint must not be found.
        self.env = {
            "PATH": f"{self.bin}:/usr/bin:/bin", "HOME": str(tmp), "STUB_LOG": str(self.log),
            "STUB_STATE": str(self.state), "TF_CHECK_CACHE": str(self.cache),
        }  # fmt: skip

    def run(self, **extra: str) -> subprocess.CompletedProcess:
        return subprocess.run(["bash", str(SCRIPT)], capture_output=True, text=True, cwd=ROOT,
                              env={**self.env, **extra}, timeout=60)  # fmt: skip

    def calls(self) -> str:
        return self.log.read_text(encoding="utf-8") if self.log.exists() else ""


@pytest.fixture
def box(tmp_path):
    return Box(tmp_path)


def test_all_checks_pass_with_caches_outside_the_workspace(box):
    result = box.run()
    assert result.returncode == 0, result.stdout + result.stderr
    ok = "terraform-check: OK: fmt, init with the committed lock file (no backend), validate, tflint\n"
    assert result.stdout.endswith(ok)
    calls = box.calls()
    assert "init -backend=false -input=false -lockfile=readonly" in calls
    for part in ("fmt -check -recursive", " validate", "tflint --chdir=deploy/terraform --init"):
        assert part in calls, part
    assert not re.search(r"\b(plan|apply)\b", calls)
    env = (box.state / "env").read_text(encoding="utf-8")
    assert f"TF_DATA_DIR={box.cache}/data " in env and f"TFLINT_PLUGIN_DIR={box.cache}/tflint-plugins" in env
    assert (box.cache / "data").is_dir() and (box.cache / "providers").is_dir()


@pytest.mark.parametrize(
    ("extra", "message", "not_called"),
    [
        ({"FMT_RC": "3"}, "terraform fmt", " init "),
        ({"VALIDATE_RC": "1"}, "terraform validate", "tflint --chdir=deploy/terraform --init"),
        ({"TFLINT_RC": "2"}, "tflint findings", None),
        ({"INIT_RC": "1"}, "terraform init (the committed lock file", " validate"),  # registry answers: a real error
        ({"TFLINT_INIT_RC": "1"}, "tflint --init (above)", "--format compact"),
        ({"GIT_CHANGES": "1"}, "the checks changed the workspace", None),
    ],
)
def test_findings_make_the_build_red(box, extra, message, not_called):
    result = box.run(**extra)
    assert result.returncode == 1, result.stdout + result.stderr
    assert f"terraform-check: FAILED: {message}" in result.stdout
    if not_called:
        assert not_called not in box.calls()


@pytest.mark.parametrize(
    ("extra", "message"),
    [
        ({"INIT_RC": "1", "CURL_RC": "7"}, "terraform init could not reach the provider registry"),
        ({"TFLINT_INIT_RC": "1", "CURL_RC": "28"}, "tflint --init could not reach GitHub"),
    ],
)
def test_no_network_makes_the_build_unstable_not_green(box, extra, message):
    result = box.run(**extra)
    assert result.returncode == 3, result.stdout + result.stderr
    assert f"terraform-check: COULD NOT RUN: {message}" in result.stdout and "UNSTABLE" in result.stdout


@pytest.mark.parametrize("tool", ["terraform", "tflint"])
def test_a_missing_tool_makes_the_build_unstable(box, tool):
    (box.bin / tool).unlink()
    result = box.run()
    assert result.returncode == 3
    assert f"terraform-check: COULD NOT RUN: {tool} is not installed" in result.stdout
    assert " fmt " not in box.calls()
