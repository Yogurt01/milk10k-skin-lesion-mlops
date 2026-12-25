"""deploy/scripts/k8s_secrets.py builds the session's Secrets from .env without printing a value, and the manifests
under deploy/k8s parse and pin their images by digest."""

from __future__ import annotations

import base64
import importlib.util
import json
import sys
from pathlib import Path

import pytest

yaml = pytest.importorskip("yaml")

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("k8s_secrets", ROOT / "deploy" / "scripts" / "k8s_secrets.py")
k8s_secrets = importlib.util.module_from_spec(_spec)
sys.modules["k8s_secrets"] = k8s_secrets
_spec.loader.exec_module(k8s_secrets)

FAKE = {name: f"value-of-{name.lower()}" for m in k8s_secrets.SECRETS.values() for name in m.values()}
FAKE["AIRFLOW_DB_PASSWORD"] = "p@ss/word:%"  # characters a URL must escape


def test_secrets_map_only_named_variables_and_escape_the_connection():
    items = {(i["metadata"]["namespace"], i["metadata"]["name"]): i for i in k8s_secrets.manifests(FAKE)}
    creds = items[("batch", "lake-job-credentials")]["data"]
    assert sorted(creds) == ["AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY"]
    assert base64.b64decode(creds["AWS_ACCESS_KEY_ID"]).decode() == FAKE["LAKE_S3_ACCESS_KEY"]
    connection = base64.b64decode(items[("airflow", "airflow-metadata")]["data"]["connection"]).decode()
    assert connection.endswith("@airflow-db.airflow.svc.cluster.local:5432/airflow")
    assert "p%40ss%2Fword%3A%25" in connection
    assert set(items[("lake", "minio-init")]["data"]) == {"init.sh", "lake-policy.json"}


def test_missing_variables_are_named_and_nothing_is_applied(monkeypatch, capsys):
    monkeypatch.setattr(k8s_secrets, "read_env", lambda path=None: {**FAKE, "AIRFLOW_JWT_SECRET": ""})
    monkeypatch.setattr(k8s_secrets.subprocess, "run", lambda *a, **k: pytest.fail("kubectl must not run"))
    assert k8s_secrets.main([]) == 1
    err = capsys.readouterr().err
    assert "AIRFLOW_JWT_SECRET" in err and "value-of" not in err


def test_apply_sends_values_on_stdin_and_prints_names_only(monkeypatch, capsys):
    seen = {}

    class Done:
        returncode, stdout = 0, "secret/minio-root created\n"

    def fake_run(argv, **kwargs):
        seen["argv"], seen["input"] = argv, kwargs["input"]
        return Done()

    monkeypatch.setattr(k8s_secrets, "read_env", lambda path=None: FAKE)
    monkeypatch.setattr(k8s_secrets.subprocess, "run", fake_run)
    assert k8s_secrets.main([]) == 0
    assert seen["argv"] == ["kubectl", "apply", "-f", "-"] and json.loads(seen["input"])["kind"] == "List"
    assert "value-of" not in capsys.readouterr().out and not any("value-of" in a for a in seen["argv"])


@pytest.mark.parametrize("path", sorted((ROOT / "deploy" / "k8s").rglob("*.yaml")), ids=lambda p: p.name)
def test_manifests_parse_and_pin_images(path):
    for doc in yaml.safe_load_all(path.read_text()):
        assert doc and doc.get("kind") and doc.get("metadata", {}).get("name")
        spec = doc.get("spec", {})
        pod = spec.get("template", {}).get("spec", {}) if "template" in spec else {}
        for container in pod.get("containers", []):
            assert "@sha256:" in container["image"], container["image"]
        if doc["kind"] == "SparkApplication":
            assert spec["image"] == "SPARK_IMAGE"  # filled in when applied; the registry path holds the project id
