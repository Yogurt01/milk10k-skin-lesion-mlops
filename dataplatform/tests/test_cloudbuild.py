"""The Cloud Build configs pass the offline check, and the check catches a broken config."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

pytest.importorskip("yaml")

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("check_cloudbuild", ROOT / "tools" / "check_cloudbuild.py")
check_cloudbuild = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(check_cloudbuild)


@pytest.mark.parametrize("image", sorted(check_cloudbuild.IMAGES))
def test_config_passes(image):
    assert check_cloudbuild.check_config(ROOT / "cloudbuild" / f"{image}.yaml") == []


def test_broken_config_is_reported(tmp_path):
    text = (ROOT / "cloudbuild" / "spark.yaml").read_text()
    broken = text.replace("--target=runtime", "--target=nosuchstage").replace("${_GIT_SHA}", "latest")
    broken = broken.replace("logging: CLOUD_LOGGING_ONLY", "logging: LEGACY") + "\nunknown_key: 1\n"
    path = tmp_path / "spark.yaml"
    path.write_text(broken)
    problems = "\n".join(check_cloudbuild.check_config(path))
    for expected in ("target 'nosuchstage'", "is not <region>", "CLOUD_LOGGING_ONLY", "unknown top-level keys"):
        assert expected in problems


def test_buildx_config_must_push_with_a_pinned_buildkit_and_no_images_list(tmp_path):
    text = (ROOT / "cloudbuild" / "airflow.yaml").read_text()
    assert "buildx build --push" in text and "images:" not in text.split("steps:")[1]
    path = tmp_path / "airflow.yaml"
    path.write_text(
        text.replace("moby/buildkit@sha256:", "moby/buildkit:latest#").replace(" --push", "") + "images:\n  - x\n"
    )
    problems = "\n".join(check_cloudbuild.check_config(path))
    for expected in ("buildx build --push", "not a pinned moby/buildkit", "no images: list"):
        assert expected in problems


def test_gcloudignore_is_an_allowlist():
    lines = [ln for ln in (ROOT / ".gcloudignore").read_text().splitlines() if ln and not ln.startswith("#")]
    assert lines[0] == "/*"
    assert "**/.env" in lines
    never = {".env", "docs", "tests", "compose", "deploy"}
    assert not any(ln.startswith("!") and ln.strip("!/") in never for ln in lines)
