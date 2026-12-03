"""Jenkins GKE deploy stage (Jenkinsfile, ci/, scripts/gke_ci.sh; deploy/README.md), checked offline.

- The pipeline text: opt-in parameter (default false in the Jenkinsfile and in jobs.groovy), the order of the stage's
  steps, the approval inside a 15-minute timeout for admin only, clean-up in `post always`, static values only as
  credentials, no unsafe flags.
- scripts/gke_ci.sh with stand-in kubectl, helm, docker and curl (each logs its arguments): a fake token, project,
  endpoint and e-mail never reach stdout or stderr (also with SHELLOPTS=xtrace), the token is never an argument, and
  a stale token or one written before the prompt is refused before any command runs.
Nothing here talks to Google Cloud, a registry or a cluster.
"""

import os
import re
import subprocess
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
JENKINSFILE = (ROOT / "Jenkinsfile").read_text(encoding="utf-8")
JOBS = (ROOT / "ci/jenkins/jobs.groovy").read_text(encoding="utf-8")
CASC = (ROOT / "ci/jenkins/casc.yaml").read_text(encoding="utf-8")
COMPOSE = (ROOT / "ci/compose.yaml").read_text(encoding="utf-8")
SCRIPT = ROOT / "scripts/gke_ci.sh"
GKE_CI = SCRIPT.read_text(encoding="utf-8")

FAKE_PROJECT = "fake-proj-4242"
FAKE_SA = f"milk10k-ci@{FAKE_PROJECT}.iam.gserviceaccount.com"
FAKE_TOKEN = "ya29.FAKE-TOKEN-7f3c9a"
FAKE_IP = "198.51.100.77"
FAKE_REPO = f"us-central1-docker.pkg.dev/{FAKE_PROJECT}/milk10k/milk10k-api"
FAKE_BUCKET = f"{FAKE_PROJECT}-milk10k-model"
NEVER_SHOWN = (FAKE_PROJECT, FAKE_SA, FAKE_TOKEN, FAKE_IP)
TAG = "12-abcdef0"


def gke_stage() -> str:
    start = JENKINSFILE.index("stage('GKE deploy')")
    return JENKINSFILE[start : JENKINSFILE.index("\n    post {", start)]


# --- the pipeline text ----------------------------------------------------------------------------------------------


def test_deploy_gke_parameter_is_off_by_default_in_both_places():
    assert re.search(r"booleanParam\(name: 'DEPLOY_GKE', defaultValue: false,", JENKINSFILE)
    assert re.search(r"booleanParam\('DEPLOY_GKE', false, '", JOBS)
    assert "defaultValue: true" not in JENKINSFILE


def test_gke_stage_is_opt_in_and_comes_after_the_kubernetes_stage():
    assert JENKINSFILE.index("stage('Kubernetes')") < JENKINSFILE.index("stage('GKE deploy')")
    assert "when { expression { return params.DEPLOY_GKE == true } }" in gke_stage()


def test_gke_stage_order_checks_static_values_before_the_prompt_and_the_token_after():
    stage = gke_stage()
    order = ["gke_ci.sh check-static", "input message:", "gke_ci.sh check-token", "gke_ci.sh push",
             "gke_ci.sh deploy", "gke_ci.sh verify"]  # fmt: skip
    positions = [stage.index(step) for step in order]
    assert positions == sorted(positions), dict(zip(order, positions, strict=True))


def test_approval_waits_at_most_15_minutes_for_admin_only():
    stage = gke_stage()
    assert re.search(r"timeout\(time: 15, unit: 'MINUTES'\) \{\s*input message:", stage)
    assert re.search(r"input message: .*\n\s*ok: 'Deploy to GKE', submitter: 'admin'", stage)
    message = re.search(r'input message: "([^"]*)"', stage).group(1)
    assert "GKE_" not in message  # no static value (project, registry path) in the prompt


def test_pipeline_timeout_leaves_room_for_the_approval_and_the_gke_stage():
    options = JENKINSFILE[JENKINSFILE.index("    options {") : JENKINSFILE.index("    parameters {")]
    assert "timeout(time: 90, unit: 'MINUTES')" in options
    assert "options { timeout(time: 45, unit: 'MINUTES') }" in gke_stage()


def test_cleanup_runs_in_post_always():
    assert re.search(r"post \{\s*always \{\s*sh 'scripts/gke_ci.sh cleanup'", gke_stage())


def test_only_the_static_values_are_jenkins_credentials():
    ids = re.findall(r"string\(credentialsId: '([^']+)', variable: '([^']+)'\)", gke_stage())
    assert ids == [("gke-project", "GKE_PROJECT"), ("gke-endpoint", "GKE_ENDPOINT"),
                   ("gke-image-repo", "GKE_IMAGE_REPO"), ("gke-model-bucket", "GKE_MODEL_BUCKET")]  # fmt: skip
    for cid, name in [("gke-project", "project"), ("gke-endpoint", "endpoint"), ("gke-image-repo", "image_repo"),
                      ("gke-model-bucket", "model_bucket")]:  # fmt: skip
        assert re.search(rf'id: {cid}\n.*\n\s+secret: "\$\{{readFile:/run/secrets/gke/{name}:-\}}"', CASC), cid
    assert "token" not in CASC.split("Static values of the GKE deploy stage")[1].split("jobs:")[0]


def test_no_unsafe_flags_in_the_stage_or_its_script():
    for text in (gke_stage(), GKE_CI):
        code = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith(("#", "//")))
        assert "service.type" not in code
        assert "--reuse-values" not in code
        assert "--token" not in code
        assert not re.search(r"--password(?!-stdin)", code)
        for login in re.findall(r"^\s*(?:run\s+)?docker login\b.*$", code, re.M):
            assert "--password-stdin" in login and not re.search(r"\s-p(\s|$)", login), login
    assert re.search(r"^\s*run docker login -u oauth2accesstoken --password-stdin ", GKE_CI, re.M)
    for tool in ("tokeninfo", "gcloud ", "python"):
        assert not re.search(rf"^[^#\n]*{tool}", GKE_CI, re.M), tool


def test_secrets_directory_is_mounted_read_only_and_created_by_ci_up():
    assert re.search(
        r"- type: bind\n\s+source: \./secrets/gke\n\s+target: /run/secrets/gke\n\s+read_only: true\n"
        r"\s+bind:\n\s+create_host_path: false",
        COMPOSE,
    )
    recipe = re.search(r"^ci-up:.*\n((?:\t.*\n)+)", (ROOT / "Makefile").read_text(encoding="utf-8"), re.M).group(1)
    assert recipe.index("mkdir -p ci/secrets/gke && chmod 700 ci/secrets/gke") < recipe.index("up -d --build --wait")
    assert subprocess.run(["git", "check-ignore", "-q", "ci/secrets/gke/token"], cwd=ROOT).returncode == 0


# --- scripts/gke_ci.sh with stand-in binaries ----------------------------------------------------------------------

STUB = """#!/usr/bin/env bash
{{ set +x; }} 2>/dev/null
echo "{name} $*" >> "$STUB_LOG"
{body}
"""
KUBECONFIG_CHECK = """if [ -n "${KUBECONFIG:-}" ]; then
  if [ "$(stat -c %a "$KUBECONFIG")" != 600 ]; then echo "kubeconfig mode" >&2; exit 98; fi
  if grep -qF -- "token: $FAKE_TOKEN" "$KUBECONFIG" && grep -qF -- "https://$FAKE_IP" "$KUBECONFIG"; then
    echo kubeconfig-ok >> "$STUB_STATE/notes"
  fi
fi"""
STUBS = {
    "kubectl": KUBECONFIG_CHECK
    + """
echo "deployment milk10k-api successfully rolled out on https://$FAKE_IP for $FAKE_SA"
exit 0""",
    "helm": KUBECONFIG_CHECK
    + """
echo "Release milk10k-api upgraded: image $FAKE_REPO in $FAKE_PROJECT"
exit 0""",
    "curl": "exit 0",
    "docker": """case "$1" in
  login)
    pw="$(cat)"
    if [ "$pw" != "$FAKE_TOKEN" ]; then echo "Error: wrong password" >&2; exit 1; fi
    case "${DOCKER_CONFIG:-}" in "$GKE_CI_WORK"/*) ;; *) echo "not the temporary Docker config" >&2; exit 97;; esac
    if [ -n "${DOCKER_LOGIN_FAIL:-}" ]; then
      echo "Error response from daemon: Get https://$FAKE_IP: denied" >&2; exit 1
    fi
    echo login-stdin-ok >> "$STUB_STATE/notes"; echo "Login Succeeded";;
  push) echo "The push refers to repository [$2]"; echo "digest: sha256:0123 size: 856";;
esac
exit 0""",
}
FAKE_K8S_DEPLOY = """#!/usr/bin/env bash
{ set +x; } 2>/dev/null
echo "K8S_IMAGE=$K8S_IMAGE K8S_PARITY_JUNIT=$K8S_PARITY_JUNIT" > "$STUB_STATE/k8s"
echo "KUBECONFIG_SET=${KUBECONFIG:+yes} ARGS=$*" >> "$STUB_STATE/k8s"
echo "k8s: testing Pod milk10k-api-x ($K8S_IMAGE:$2) via https://$FAKE_IP as $FAKE_SA"
"""


class Box:
    def __init__(self, tmp: Path):
        self.bin = tmp / "bin"
        self.bin.mkdir()
        for name, body in STUBS.items():
            path = self.bin / name
            path.write_text(STUB.format(name=name, body=body), encoding="utf-8")
            path.chmod(0o755)
        fake_k8s = tmp / "fake_k8s_deploy.sh"
        fake_k8s.write_text(FAKE_K8S_DEPLOY, encoding="utf-8")
        fake_k8s.chmod(0o755)
        self.dir = tmp / "gke"
        self.dir.mkdir(mode=0o700)
        self.work = tmp / "work" / ".gke-ci"
        self.state = tmp / "state"
        self.state.mkdir()
        self.log = tmp / "calls.log"
        env = {k: v for k, v in os.environ.items() if not k.startswith(("GKE_", "DOCKER_", "KUBECONFIG", "SHELLOPTS"))}
        env.update(
            PATH=f"{self.bin}:{env['PATH']}", STUB_LOG=str(self.log), STUB_STATE=str(self.state),
            GKE_CI_DIR=str(self.dir), GKE_CI_WORK=str(self.work), GKE_CI_K8S_DEPLOY=str(fake_k8s),
            GKE_PROJECT=FAKE_PROJECT, GKE_ENDPOINT=FAKE_IP, GKE_IMAGE_REPO=FAKE_REPO, GKE_MODEL_BUCKET=FAKE_BUCKET,
            FAKE_PROJECT=FAKE_PROJECT, FAKE_SA=FAKE_SA, FAKE_TOKEN=FAKE_TOKEN, FAKE_IP=FAKE_IP, FAKE_REPO=FAKE_REPO,
        )  # fmt: skip
        self.env = env
        (self.dir / "ca").write_text("RkFLRS1DQQ==", encoding="utf-8")

    def token(self, minted_age: int = 0, mtime_age: int = 0) -> None:
        now = int(time.time())
        (self.dir / "token").write_text(FAKE_TOKEN, encoding="utf-8")
        (self.dir / "minted_at").write_text(str(now - minted_age), encoding="utf-8")
        os.utime(self.dir / "token", (now - mtime_age, now - mtime_age))

    def run(self, *args: str, xtrace: bool = False, **extra: str) -> subprocess.CompletedProcess:
        env = {**self.env, **extra}
        if xtrace:
            env["SHELLOPTS"] = "xtrace"
        cmd = ["bash", str(SCRIPT), *args]
        return subprocess.run(cmd, capture_output=True, text=True, cwd=ROOT, env=env, timeout=60)

    def calls(self) -> str:
        return self.log.read_text(encoding="utf-8") if self.log.exists() else ""

    def notes(self) -> str:
        path = self.state / "notes"
        return path.read_text(encoding="utf-8") if path.exists() else ""


@pytest.fixture
def box(tmp_path):
    return Box(tmp_path)


def assert_nothing_shown(box: Box, result: subprocess.CompletedProcess) -> None:
    shown = result.stdout + result.stderr
    for secret in NEVER_SHOWN:
        assert secret not in shown, f"{secret!r} reached the output:\n{shown}"
    assert not re.search(r"^\+", result.stderr, re.M), "a command trace reached stderr"
    assert FAKE_TOKEN not in box.calls(), "the token was the argument of a process"


@pytest.mark.parametrize("xtrace", [False, True])
def test_check_token_accepts_a_fresh_token_written_after_the_prompt(box, xtrace):
    prompt = int(time.time()) - 5
    box.token()
    result = box.run("check-token", str(prompt), xtrace=xtrace)
    assert result.returncode == 0, result.stdout + result.stderr
    assert re.fullmatch(r"gke-ci: token ok: about (59|60) min left\n", result.stdout)
    assert_nothing_shown(box, result)
    assert box.calls() == ""


@pytest.mark.parametrize(
    ("minted_age", "mtime_age", "prompt_offset", "message"),
    [
        (700, 0, -800, "min ago"),  # minted more than 10 minutes ago
        (0, 30, -5, "before the approval prompt"),  # written before the prompt appeared
    ],
)
def test_check_token_refuses_before_any_command_runs(box, minted_age, mtime_age, prompt_offset, message):
    box.token(minted_age=minted_age, mtime_age=mtime_age)
    result = box.run("check-token", str(int(time.time()) + prompt_offset))
    assert result.returncode != 0 and message in result.stderr
    assert box.calls() == ""
    assert_nothing_shown(box, result)


def test_check_token_needs_a_token_and_the_prompt_time(box):
    result = box.run("check-token", str(int(time.time())))
    assert result.returncode != 0 and "make gke-ci-token" in result.stderr
    box.token()
    assert box.run("check-token").returncode != 0
    assert box.calls() == ""


def test_check_static_names_what_is_missing_without_printing_values(box):
    result = box.run("check-static", GKE_PROJECT="", GKE_MODEL_BUCKET="")
    assert result.returncode != 0
    for needed in ("GKE_PROJECT", "GKE_MODEL_BUCKET", "make gke-ci-static"):
        assert needed in result.stderr, needed
    assert_nothing_shown(box, result)
    ok = box.run("check-static")
    assert ok.returncode == 0 and ok.stdout == "gke-ci: static values present\n"


@pytest.mark.parametrize("xtrace", [False, True])
def test_push_logs_in_through_stdin_and_prints_only_name_and_tag(box, xtrace):
    box.token()
    result = box.run("push", TAG, xtrace=xtrace)
    assert result.returncode == 0, result.stdout + result.stderr
    assert_nothing_shown(box, result)
    assert result.stdout.endswith(f"gke-ci: pushed milk10k-api:{TAG}\n")
    assert "login-stdin-ok" in box.notes()
    calls = box.calls()
    assert f"docker push {FAKE_REPO}:{TAG}" in calls and f"docker image rm {FAKE_REPO}:{TAG}" in calls
    assert "--password-stdin" in calls


def test_cleanup_removes_the_temporary_files_after_a_failure_and_twice(box):
    box.token()
    result = box.run("push", TAG, DOCKER_LOGIN_FAIL="1")
    assert result.returncode != 0 and "docker login" in result.stderr
    assert_nothing_shown(box, result)
    assert box.work.exists()
    for _ in range(2):
        cleaned = box.run("cleanup")
        assert cleaned.returncode == 0, cleaned.stderr
        assert not box.work.exists()


@pytest.mark.parametrize("xtrace", [False, True])
def test_deploy_upgrades_with_the_gke_values_through_a_private_kubeconfig(box, xtrace):
    box.token()
    result = box.run("deploy", TAG, xtrace=xtrace)
    assert result.returncode == 0, result.stdout + result.stderr
    assert_nothing_shown(box, result)
    helm = next(line for line in box.calls().splitlines() if line.startswith("helm "))
    for part in ("upgrade --install milk10k-api k8s/milk10k-api -n milk10k -f k8s/values-gke.yaml",
                 f"--set image.tag={TAG}", f"--set image.repository={FAKE_REPO}",
                 f"--set model.gcs.bucket={FAKE_BUCKET}", "--rollback-on-failure --timeout 10m"):  # fmt: skip
        assert part in helm, part
    assert "kubectl -n milk10k rollout status deployment/milk10k-api --timeout=300s" in box.calls()
    assert box.notes().count("kubeconfig-ok") == 2  # helm and kubectl both got the token through the file
    assert (box.work / "kubeconfig").stat().st_mode & 0o777 == 0o600
    assert box.work.stat().st_mode & 0o777 == 0o700


def test_verify_runs_the_shared_smoke_and_parity_step_against_the_registry_image(box):
    box.token()
    result = box.run("verify", TAG)
    assert result.returncode == 0, result.stdout + result.stderr
    assert_nothing_shown(box, result)
    k8s = (box.state / "k8s").read_text(encoding="utf-8")
    assert f"K8S_IMAGE={FAKE_REPO} " in k8s and "K8S_PARITY_JUNIT=reports/junit-parity-gke.xml" in k8s
    assert "KUBECONFIG_SET=yes" in k8s and f"ARGS=test {TAG}" in k8s
