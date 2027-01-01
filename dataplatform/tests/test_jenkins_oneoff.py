"""The one-off job of the main project's Jenkinsfile: one commit, no triggers, the GKE deploy off, and a guard on the
commit before any request to Jenkins (ci/main-ci-oneoff-job.xml, ci/jenkins_job.sh oneoff-*)."""

from __future__ import annotations

import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
JOB = ET.parse(ROOT / "ci" / "main-ci-oneoff-job.xml").getroot()


def test_the_job_runs_the_main_jenkinsfile_at_one_commit_without_triggers():
    assert JOB.findtext("definition/scriptPath") == "Jenkinsfile"
    assert JOB.findtext("definition/scm/branches/hudson.plugins.git.BranchSpec/name") == "@SHA@"
    assert [n.text for n in JOB.iter("name") if n.text and "@" in n.text] == ["@SHA@"]
    assert JOB.findtext("definition/scm/userRemoteConfigs/hudson.plugins.git.UserRemoteConfig/url") == "@REPO_URL@"
    assert not list(JOB.iter("hudson.triggers.SCMTrigger")) and not list(JOB.iter("hudson.triggers.TimerTrigger"))


def test_the_gke_deploy_parameter_is_declared_off():
    params = {
        p.findtext("name"): p.findtext("defaultValue") for p in JOB.iter("hudson.model.BooleanParameterDefinition")
    }
    assert params == {"DEPLOY_GKE": "false"}
    script = (ROOT / "ci" / "jenkins_job.sh").read_text()
    assert "buildWithParameters?DEPLOY_GKE=false" in script


def test_register_refuses_anything_but_a_full_commit_sha_before_any_request():
    for sha in ["", "abc", "f" * 40, "HEAD"]:
        result = subprocess.run(
            ["bash", "ci/jenkins_job.sh", "oneoff-register", sha],
            cwd=ROOT,
            capture_output=True,
            text=True,
            env={"PATH": "/usr/bin:/bin", "JENKINS_URL": "http://127.0.0.1:9"},
        )
        assert result.returncode == 2, sha
        assert "full 40-character sha" in result.stderr
