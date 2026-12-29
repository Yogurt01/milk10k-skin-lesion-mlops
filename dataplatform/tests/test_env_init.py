"""make env (tools/env_init.py): every credential of .env.example gets a value, existing values are kept, names only
are printed, and the two data folders come only from the environment."""

from __future__ import annotations

import re
import stat
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import env_init  # noqa: E402

EXAMPLE = (ROOT / ".env.example").read_text()


def names_with_empty_values(text: str) -> set[str]:
    return {m.group(1) for m in re.finditer(r"^([A-Z0-9_]+)=\s*$", text, re.M)}


def test_every_credential_a_profile_needs_gets_a_value():
    makefile = (ROOT / "Makefile").read_text()
    required = set()
    for group in ("REQUIRED_lake", "CLINIC_ACCOUNTS", "AIRFLOW_SECRETS", "FEAST_SECRETS"):
        line = re.search(rf"^{group} :=((?:.*\\\n)*.*)$", makefile, re.M).group(1)
        required |= {n for n in line.replace("\\\n", " ").split() if not n.startswith("$(")}
    assert required, "no names parsed from the Makefile"
    text, added, missing = env_init.init(EXAMPLE, {})
    assert required <= set(added)
    assert not (required & names_with_empty_values(text))
    assert missing == ["DP_DATA_DIR", "DP_REPORTS_DIR"]


def test_existing_values_are_kept_and_optional_names_stay_empty():
    text = EXAMPLE.replace("CATALOG_DB_PASSWORD=\n", "CATALOG_DB_PASSWORD=keep-me\n")
    filled, added, _ = env_init.init(text, {})
    assert "CATALOG_DB_PASSWORD=keep-me" in filled.splitlines()
    assert "CATALOG_DB_PASSWORD" not in added
    for optional in ("JENKINS_USER", "JENKINS_API_TOKEN", "TRINO_PORT", "AIRFLOW_PORT"):
        assert f"{optional}=" in filled.splitlines()
    again, added_again, _ = env_init.init(filled, {})
    assert again == filled and added_again == []


def test_folders_come_from_the_environment_only_when_empty():
    text, added, missing = env_init.init(EXAMPLE, {"DP_DATA_DIR": "/data/x", "DP_REPORTS_DIR": "/reports/y"})
    assert "DP_DATA_DIR=/data/x" in text.splitlines() and "DP_REPORTS_DIR" in added and missing == []
    kept = EXAMPLE.replace("DP_DATA_DIR=\n", "DP_DATA_DIR=/already/set\n")
    text, _, _ = env_init.init(kept, {"DP_DATA_DIR": "/other"})
    assert "DP_DATA_DIR=/already/set" in text.splitlines()


def test_lake_user_is_named_lake_and_secrets_are_hex():
    text, _, _ = env_init.init(EXAMPLE, {})
    values = dict(line.split("=", 1) for line in text.splitlines() if "=" in line and not line.startswith("#"))
    assert values["LAKE_S3_ACCESS_KEY"] == "lake"
    for name in ("MINIO_ROOT_PASSWORD", "LAKE_S3_SECRET_KEY", "CLINIC_CDC_PASSWORD", "VALKEY_PASSWORD"):
        assert re.fullmatch(r"[0-9a-f]{48}", values[name]), name
    for name in ("MINIO_ROOT_USER", "CATALOG_DB_USER", "CLINIC_READER_USER", "CLINIC_CDC_USER"):
        assert re.fullmatch(r"[a-z][a-z0-9_]*", values[name]), name


def test_script_creates_the_file_with_mode_600_and_prints_names_only(tmp_path):
    (tmp_path / ".env.example").write_text(EXAMPLE)
    env = {"PATH": "/usr/bin:/bin"}
    run = subprocess.run(
        [sys.executable, str(ROOT / "tools/env_init.py"), str(tmp_path / ".env")],
        capture_output=True,
        text=True,
        env=env,
        check=True,
    )
    written = (tmp_path / ".env").read_text()
    assert stat.S_IMODE((tmp_path / ".env").stat().st_mode) == 0o600
    assert "created .env from .env.example" in run.stdout
    assert "still to set in .env (folders outside the repository): DP_DATA_DIR, DP_REPORTS_DIR" in run.stdout
    secrets = [v for v in re.findall(r"=([0-9a-f]{48})$", written, re.M)]
    assert secrets and not any(s in run.stdout + run.stderr for s in secrets)
    assert str(tmp_path) not in run.stdout
