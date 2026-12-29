"""The session redaction wrapper (deploy/scripts/redact.py): both streams masked, the exit code kept."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "deploy" / "scripts" / "redact.py"
sys.path.insert(0, str(SCRIPT.parent))
import redact  # noqa: E402

NUMBER, PROJECT = "987654321012", "example-proj-4242"


def values(tmp_path: Path) -> Path:
    path = tmp_path / "redact.json"
    path.write_text(json.dumps({"<project-number>": NUMBER, "<project>": PROJECT}))
    return path


def test_the_wrapper_masks_a_project_number_and_the_home_path_on_both_streams(tmp_path):
    home = str(Path.home())
    child = (
        "import sys\n"
        f"print('{NUMBER}-compute@developer.gserviceaccount.com in projects/{PROJECT}')\n"
        f"print('kubeconfig: {home}/data/gke/kubeconfig', file=sys.stderr)\n"
        f"print('project number {NUMBER}', file=sys.stderr)\n"
        "sys.exit(3)\n"
    )
    result = subprocess.run(
        [sys.executable, str(SCRIPT), "--", sys.executable, "-c", child],
        capture_output=True,
        text=True,
        env={"DP_REDACT_FILE": str(values(tmp_path)), "GKE_PROJECT": PROJECT, "HOME": home, "PATH": "/usr/bin:/bin"},
        timeout=60,
    )
    assert result.returncode == 3
    both = result.stdout + result.stderr
    assert NUMBER not in both and PROJECT not in both and home not in both
    assert "<account> in projects/<project>" in result.stdout
    assert "kubeconfig: ~/data/gke/kubeconfig" in result.stderr
    assert "project number <project-number>" in result.stderr


def test_mask_patterns_and_what_it_leaves_alone(tmp_path, monkeypatch):
    monkeypatch.setattr(redact, "DATAPLATFORM", tmp_path)  # never the developer's own .env
    monkeypatch.setenv("DP_REDACT_FILE", str(values(tmp_path)))
    pairs = redact.load_pairs()
    text = (
        "lan 192.168.1.23 pod 10.8.2.9 node 172.20.0.4 public 8.8.8.8; token ya29.a0AfB_xyz-123; "
        "billing 01AB23-45CD67-89EF01; bytes 113999998423; mail someone@example.com"
    )
    masked = redact.mask(text, pairs)
    assert masked == (
        "lan <private-ip> pod <private-ip> node <private-ip> public 8.8.8.8; token <token>; "
        "billing <billing>; bytes 113999998423; mail <account>"
    )


def test_a_missing_command_exits_127(tmp_path, monkeypatch):
    monkeypatch.setattr(redact, "DATAPLATFORM", tmp_path)  # never the developer's own .env
    monkeypatch.setenv("DP_REDACT_FILE", str(values(tmp_path)))
    assert redact.main(["--", "no-such-command-here"]) == 127
