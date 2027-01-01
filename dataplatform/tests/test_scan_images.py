"""The image scan counts Trivy findings, applies the CRITICAL policy with dated ignore entries and its exit codes."""

from __future__ import annotations

import importlib.util
import json
import re
import subprocess
import sys
from datetime import date
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("scan_images", ROOT / "tools" / "scan_images.py")
scan_images = importlib.util.module_from_spec(_spec)
sys.modules["scan_images"] = scan_images  # dataclasses look the module up by name
_spec.loader.exec_module(scan_images)

TRIVY = "aquasec/trivy@sha256:" + "0" * 64
REPORT = {
    "Results": [
        {"Target": "Java", "Class": "lang-pkgs", "Vulnerabilities": [
            {"VulnerabilityID": "CVE-1", "Severity": "CRITICAL", "PkgName": "netty", "InstalledVersion": "4.2.7",
             "FixedVersion": "4.2.17"},
            {"VulnerabilityID": "CVE-2", "Severity": "HIGH", "PkgName": "jackson", "InstalledVersion": "2.1"},
        ]},
        {"Target": "debian", "Class": "os-pkgs", "Vulnerabilities": [
            {"VulnerabilityID": "CVE-3", "Severity": "CRITICAL", "PkgName": "libxml2", "InstalledVersion": "2.9"},
        ]},
        {"Target": "Python", "Class": "lang-pkgs", "Vulnerabilities": None},
    ]
}  # fmt: skip


def result(name: str = "spark") -> scan_images.Result:
    found = scan_images.findings_of(REPORT)
    return scan_images.Result(name, "img:1", "scanned", 1.0, scan_images.count(found), found)


def test_counts_split_by_severity_and_fix():
    r = result()
    assert r.counts == {("CRITICAL", True): 1, ("CRITICAL", False): 1, ("HIGH", False): 1}
    line = scan_images.summary([r]).splitlines()[1].split()
    assert line[:6] == ["spark", "scanned", "2", "1", "1", "0"]  # CRITICAL 2 (1 fixable), HIGH 1 (0 fixable)


def test_only_fixable_critical_findings_block_and_ignores_need_a_live_entry_for_the_image():
    today = date(2027, 1, 10)
    blocking, expired = scan_images.policy_failures([result()], [], today)
    assert blocking == ["spark: CVE-1 in netty 4.2.7 (fixed in 4.2.17)"] and expired == []  # CVE-3 has no fix
    live = {"id": "CVE-1", "image": "spark", "reason": "r", "added": "2027-01-01", "expires": "2027-03-01"}
    assert scan_images.policy_failures([result()], [live], today) == ([], [])
    other_image = dict(live, image="feast")
    assert scan_images.policy_failures([result()], [other_image], today)[0]  # an entry covers one image only
    old = dict(live, added="2026-10-01", expires="2026-12-31")
    blocking, expired = scan_images.policy_failures([result()], [old], today)
    assert blocking and expired == ["CVE-1 (spark, expired 2026-12-31)"]


def test_ignore_entries_need_every_field_and_at_most_90_days(tmp_path):
    pytest.importorskip("yaml")
    path = tmp_path / "ignore.yaml"
    path.write_text("ignores:\n  - {id: CVE-1, image: spark, reason: r, added: 2027-01-01, expires: 2027-04-01}\n")
    assert scan_images.load_ignores(path)[0]["id"] == "CVE-1"
    path.write_text("ignores:\n  - {id: CVE-1, image: spark, reason: r, added: 2027-01-01, expires: 2027-04-02}\n")
    with pytest.raises(ValueError, match="90 days"):
        scan_images.load_ignores(path)
    path.write_text("ignores:\n  - {id: CVE-1, image: spark, added: 2027-01-01, expires: 2027-02-01}\n")
    with pytest.raises(ValueError, match="reason"):
        scan_images.load_ignores(path)
    assert scan_images.load_ignores(tmp_path / "missing.yaml") == []
    committed = scan_images.load_ignores(ROOT / "ci" / "trivyignore.yaml")  # the committed file parses
    makefile = (ROOT / "Makefile").read_text()
    scanned = set(re.findall(r"--(?:image|remote) ([a-z]+)=", makefile))
    assert {"minio", "debezium"} <= scanned
    assert all(entry["image"] in scanned for entry in committed)


def fake_docker(monkeypatch, built: set[str]):
    calls = []

    def run(cmd, capture_output=True, text=False):
        calls.append(cmd)
        if cmd[:3] == ["docker", "image", "inspect"]:
            return subprocess.CompletedProcess(cmd, 0 if cmd[3] in built else 1, "", "")
        stdout = json.dumps(REPORT) if "--format" in cmd else ""
        return subprocess.CompletedProcess(cmd, 0, stdout, "")

    monkeypatch.setattr(scan_images.subprocess, "run", run)
    return calls


def test_exit_codes_report_only_enforced_and_not_built(monkeypatch, tmp_path):
    base = ["--trivy", TRIVY, "--out", str(tmp_path), "--ignore-file", str(tmp_path / "none.yaml")]
    calls = fake_docker(monkeypatch, built={"img:1"})
    assert scan_images.main([*base, "--image", "spark=img:1", "--remote", "minio=m@sha256:1"]) == 0  # report only
    scans = [c for c in calls if "--format" in c]
    assert [c[c.index("--image-src") + 1] for c in scans] == ["docker", "docker,remote"]
    assert all("--memory" in c and c[c.index("--memory") + 1] == "1g" and TRIVY in c for c in scans)
    # every Trivy container, the database refresh included, uses the host's network (DNS and IPv6 on the bridge)
    trivy_runs = [c for c in calls if TRIVY in c]
    assert trivy_runs and all(c[c.index("--network") + 1] == "host" for c in trivy_runs)
    assert {"--skip-db-update", "--skip-java-db-update"} <= set(scans[0])
    assert (tmp_path / "summary.txt").is_file() and (tmp_path / "spark.json").is_file()
    assert scan_images.main([*base, "--image", "spark=img:1", "--fail-on", "critical"]) == 1
    assert scan_images.main([*base, "--image", "spark=img:1", "--image", "flink=img:2"]) == 3  # flink not built
    assert scan_images.main(["--trivy", "aquasec/trivy:latest", "--out", str(tmp_path)]) == 2  # not by digest


def test_the_jenkins_stage_enforces_the_critical_policy():
    stage = (ROOT / "ci" / "Jenkinsfile").read_text().split("stage('Image scan')", 1)[1]
    assert "SCAN_FAIL_ON = 'critical'" in stage


def test_the_committed_ignore_file_loads_and_names_the_fix_for_images_we_build():
    entries = scan_images.load_ignores(ROOT / "ci" / "trivyignore.yaml")
    built = [e for e in entries if e["image"] in {"spark", "flink", "feast", "airflow"}]
    assert {(e["id"], e["image"]) for e in built} == {
        ("CVE-2022-46337", "spark"),
        ("CVE-2026-75595", "spark"),
        ("CVE-2022-46337", "feast"),
        ("CVE-2026-75595", "feast"),
        ("CVE-2026-111497", "flink"),
    }
    for entry in built:
        assert re.search(r"fixed in|fix is in", entry["reason"]), entry["id"]
