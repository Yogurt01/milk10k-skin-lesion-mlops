"""Pure parts of the orchestration stage: the GX gate's exit-code contract, the dataset parameter, the snapshot
digest and the Airflow secrets filler (no Airflow, no Spark, no Docker)."""

from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
for folder in ("airflow/dags", "spark/jobs", "tools"):
    sys.path.insert(0, str(ROOT / folder))

import airflow_secrets  # noqa: E402
import snapshot_report  # noqa: E402
from dp_common.gate import DATA_FAILURE, INFRA_ERROR, PASS, gate_outcome  # noqa: E402
from dp_common.params import DATASET_PATTERN, valid_dataset_id  # noqa: E402


@pytest.mark.parametrize(("code", "outcome"), [(0, PASS), (1, DATA_FAILURE), (2, INFRA_ERROR), (137, INFRA_ERROR)])
def test_gate_outcome(code, outcome):
    assert gate_outcome(code) == outcome


def test_dataset_ids_of_the_release_list_are_valid_and_paths_are_not():
    releases = (ROOT / "ingest" / "dataset_releases.csv").read_text().splitlines()[1:]
    ids = [line.split(",")[0] for line in releases if line]
    assert ids and all(valid_dataset_id(i) for i in ids)
    for bad in ["", "../x", "a/b", "A", "x y", "x\n"]:
        assert not valid_dataset_id(bad)
    assert DATASET_PATTERN == r"^[a-z0-9_]+$"


def test_snapshot_digest_ignores_order_and_changes_with_any_snapshot():
    a = {"silver.isic_images": 1, "gold.image_clinical": 2}
    assert snapshot_report.digest(a) == snapshot_report.digest(dict(reversed(list(a.items()))))
    assert snapshot_report.digest(a) != snapshot_report.digest({**a, "gold.image_clinical": 3})
    assert snapshot_report.digest(a) != snapshot_report.digest({**a, "gold.image_clinical": None})
    assert re.fullmatch(r"[0-9a-f]{64}", snapshot_report.digest({}))


def test_airflow_secrets_fills_only_empty_or_missing_names():
    text = "DP_DATA_DIR=/x\nAIRFLOW_DB_USER=keep\nAIRFLOW_FERNET_KEY=\n# AIRFLOW_JWT_SECRET=commented\n"
    filled, added = airflow_secrets.fill(text)
    values = dict(line.split("=", 1) for line in filled.splitlines() if "=" in line and not line.startswith("#"))
    assert values["AIRFLOW_DB_USER"] == "keep" and values["DP_DATA_DIR"] == "/x"
    assert "AIRFLOW_DB_USER" not in added
    assert set(added) == set(airflow_secrets.GENERATORS) - {"AIRFLOW_DB_USER"}
    assert all(values[name] for name in airflow_secrets.GENERATORS)
    assert len(values["AIRFLOW_FERNET_KEY"]) == 44 and values["AIRFLOW_FERNET_KEY"].endswith("=")
    assert airflow_secrets.fill(filled)[1] == []
