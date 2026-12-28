"""The leftover check flags anything but the kept resources, treats a disabled API as empty and fails on errors."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("leftover_check", ROOT / "deploy" / "scripts" / "leftover_check.py")
leftover_check = importlib.util.module_from_spec(_spec)
sys.modules["leftover_check"] = leftover_check  # dataclasses look the module up by name
_spec.loader.exec_module(leftover_check)

PROJECT = "demo-project"


def fake_runner(results: dict[str, object], fail: dict[str, str] | None = None):
    """gcloud stand-in: results by '<group> <resource>' (a list of items), failures by the same key (stderr)."""
    fail = fail or {}

    def run(argv: list[str]) -> tuple[int, str, str]:
        key = " ".join(argv[:2])
        if key in fail:
            return 1, "", fail[key]
        return 0, json.dumps(results.get(key, [])), ""

    return run


def kept() -> dict[str, object]:
    return {
        "compute disks": [{"name": "dp-catalog"}],
        "storage buckets": [{"name": f"{PROJECT}-dp-landing"}, {"name": f"{PROJECT}-dp-lake"}],
        "artifacts repositories": [{"name": f"projects/{PROJECT}/locations/us-central1/repositories/milk10k-data"}],
        "services list": [{"config": {"name": "container.googleapis.com"}}],
    }


def test_only_kept_resources_is_clean(capsys):
    findings, errors = leftover_check.check(PROJECT, "us-central1", fake_runner(kept()))
    assert errors == []
    assert leftover_check.report(findings, errors) == 0
    assert "clean" in capsys.readouterr().out


def test_cluster_disk_and_extra_api_are_leftovers(capsys):
    results = kept()
    results["container clusters"] = [{"name": "milk10k-data"}]
    results["compute disks"] = [{"name": "dp-catalog"}, {"name": "pvc-1234"}]
    results["services list"] = [{"config": {"name": "aiplatform.googleapis.com"}}]
    findings, errors = leftover_check.check(PROJECT, "us-central1", fake_runner(results))
    assert leftover_check.report(findings, errors) == 1
    out = capsys.readouterr().out
    assert "LEFTOVER: milk10k-data" in out
    assert "LEFTOVER: pvc-1234" in out
    assert "aiplatform.googleapis.com" in out


def test_disabled_api_is_not_an_error_but_other_failures_are():
    off = "ERROR: (gcloud.filestore.instances.list) PERMISSION_DENIED: ... reason: SERVICE_DISABLED"
    findings, errors = leftover_check.check(
        PROJECT, "us-central1", fake_runner(kept(), {"filestore instances": off, "sql instances": "network down"})
    )
    by_label = {f.label: f for f in findings}
    assert by_label["Filestore instances"].note == "API off"
    assert len(errors) == 1 and "Cloud SQL" in errors[0]
    assert leftover_check.report(findings, errors) == 2


def test_every_check_passes_the_project():
    seen: list[list[str]] = []

    def run(argv):
        seen.append(argv)
        return 0, "[]", ""

    leftover_check.check(PROJECT, "europe-west1", run)
    assert len(seen) == len(leftover_check.CHECKS) + 1
    assert all(f"--project={PROJECT}" in argv for argv in seen)
    assert ["builds", "list", "--ongoing", "--region=europe-west1", f"--project={PROJECT}"] in seen


def test_gcloud_never_prompts_and_a_hang_is_a_failed_call(monkeypatch):
    seen = {}

    def fake_run(argv, **kwargs):
        seen.update(kwargs)
        raise leftover_check.subprocess.TimeoutExpired(argv, kwargs["timeout"])

    monkeypatch.setattr(leftover_check.subprocess, "run", fake_run)
    code, out, err = leftover_check.run_gcloud(["sql", "instances", "list"])
    assert seen["stdin"] is leftover_check.subprocess.DEVNULL and seen["env"]["CLOUDSDK_CORE_DISABLE_PROMPTS"] == "1"
    assert code != 0 and out == "" and "no answer" in err
    findings, errors = leftover_check.check("p", "us-central1", runner=lambda argv: (code, out, err))
    assert errors and leftover_check.report(findings, errors) == 2


def test_api_dependents_seen_in_the_project_are_expected():
    dependents = {"apptopology", "bigquerydatatransfer", "telemetry", "backupdr", "servicenetworking", "file"}
    assert {f"{name}.googleapis.com" for name in dependents} <= leftover_check.EXPECTED_SERVICES
