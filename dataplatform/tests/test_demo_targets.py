"""The one-command demos: every stage profile has demo-<stage> and stop-<stage>, `down` also stops the background job
services of its stage, and the project name reaches the Airflow job network and the replay script."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

yaml = pytest.importorskip("yaml")

ROOT = Path(__file__).resolve().parents[1]
MAKEFILE = (ROOT / "Makefile").read_text()
COMPOSE = yaml.safe_load((ROOT / "compose/compose.yaml").read_text())


def make_var(name: str) -> list[str]:
    match = re.search(rf"^{name} :=(.*)$", MAKEFILE, re.M)
    return match.group(1).split() if match else []


def test_every_profile_has_a_demo_and_a_stop_target():
    for profile in make_var("PROFILES"):
        assert re.search(rf"^demo-{profile}:", MAKEFILE, re.M), profile
        stop = rf"^stop-{profile}:.*\n(?:\t.*\n)*\t@\$\(MAKE\) down PROFILE={profile}$"
        assert re.search(stop, MAKEFILE, re.M), profile


def test_down_stops_the_background_job_services_of_its_stage():
    background = set(re.findall(r"--profile [a-z-]+ up -d --no-deps ([a-z-]+)", MAKEFILE))
    background |= set(re.findall(r"\$\(FRESHEN\) up -d --no-deps ([a-z-]+)", MAKEFILE))
    assert background == {"clinic-writer", "feast-freshen"}
    services = COMPOSE["services"]
    job_profiles = {s: set(services[s]["profiles"]) for s in background}
    down = {p: set(make_var(f"DOWN_PROFILES_{p}")) for p in make_var("PROFILES")}
    assert job_profiles["clinic-writer"] <= down["stream"] and job_profiles["clinic-writer"] <= down["freshen"]
    assert job_profiles["feast-freshen"] <= down["freshen"]
    assert "$(foreach p,$(DOWN_PROFILES_$(PROFILE)),--profile $(p)) down" in MAKEFILE


def test_project_name_reaches_the_job_network_and_the_replay_script():
    assert make_var("PROJECT") == ["milk10k-data"] and COMPOSE["name"] == "milk10k-data"
    assert "export DP_PROJECT := $(PROJECT)" in MAKEFILE
    env = COMPOSE["services"]["airflow-scheduler"]["environment"]
    assert env["DP_JOB_NETWORK"] == "${DP_PROJECT:-milk10k-data}_default"
    runner = (ROOT / "airflow/dags/dp_common/runner.py").read_text()
    assert 'os.environ.get("DP_JOB_NETWORK", "milk10k-data_default")' in runner
    assert 'docker compose -p "${DP_PROJECT:-milk10k-data}"' in (ROOT / "flink/tests/replay.sh").read_text()
