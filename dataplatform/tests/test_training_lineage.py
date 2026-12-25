"""Host tests of the training-set lineage: the content hash's rules (design §3.3) and the MLflow store fingerprint
that guards the main project's experiments (design §3.2). No Spark, Feast or MLflow here."""

from __future__ import annotations

import importlib.util
import sqlite3
import sys
from pathlib import Path

import pytest

pd = pytest.importorskip("pandas")

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "feature_repo" / "jobs"))
import training_hash  # noqa: E402

_spec = importlib.util.spec_from_file_location("log_to_mlflow", ROOT / "lineage" / "log_to_mlflow.py")
log_to_mlflow = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(log_to_mlflow)

COLUMNS = [("isic_id", "string"), ("event_timestamp", "timestamp"), ("is_malignant", "bool"),
           ("image_features__age_approx", "int"), ("image_features__sharpness", "double")]  # fmt: skip


def frame() -> pd.DataFrame:
    return pd.DataFrame({
        "isic_id": ["ISIC_2", "ISIC_1", "ISIC_3"],
        "event_timestamp": pd.to_datetime(["2024-01-02", "2024-01-01", "2024-01-03"], utc=True),
        "is_malignant": [True, False, None],
        "image_features__age_approx": [45.0, None, 60.0],  # pandas turns ints with nulls into floats
        "image_features__sharpness": [0.1, 1 / 3, float("nan")],
    })  # fmt: skip


def test_hash_ignores_row_order_and_partitioning():
    base = training_hash.content_hash(frame(), COLUMNS)
    shuffled = frame().sample(frac=1, random_state=3).reset_index(drop=True)
    halves = pd.concat([frame().iloc[2:], frame().iloc[:2]])
    assert training_hash.content_hash(shuffled, COLUMNS) == base == training_hash.content_hash(halves, COLUMNS)
    naive = frame().assign(event_timestamp=frame()["event_timestamp"].dt.tz_localize(None))
    assert training_hash.content_hash(naive, COLUMNS) == base  # a naive timestamp is read as UTC


def test_hash_changes_with_a_value_a_row_a_column_its_order_or_type():
    base = training_hash.content_hash(frame(), COLUMNS)
    changed = frame()
    changed.loc[0, "image_features__sharpness"] = 0.1 + 2**-55  # the next double: float.hex() is exact
    assert training_hash.content_hash(changed, COLUMNS) != base
    assert training_hash.content_hash(frame().iloc[:2], COLUMNS) != base
    assert training_hash.content_hash(frame(), COLUMNS[:-1]) != base
    assert training_hash.content_hash(frame(), [*COLUMNS[:3], COLUMNS[4], COLUMNS[3]]) != base
    as_double = [*COLUMNS[:3], ("image_features__age_approx", "double"), COLUMNS[4]]
    assert training_hash.content_hash(frame(), as_double) != base


def test_encoding_rules():
    enc = training_hash.encode
    assert enc(None, "string") == enc(float("nan"), "double") == enc(pd.NaT, "timestamp") == b"\\N"
    assert enc(45.0, "int") == b"45" and enc(True, "bool") == b"1" and enc(0.5, "double") == b"0x1.0000000000000p-1"
    assert enc(pd.Timestamp("1970-01-01 00:00:01", tz="UTC"), "timestamp") == b"1000000"
    assert enc(pd.Timestamp("1970-01-01 02:00:01", tz="Europe/Paris"), "timestamp") == b"3601000000"
    with pytest.raises(ValueError):
        enc(1.5, "int")
    with pytest.raises(ValueError):
        training_hash.header([("x", "decimal")])


def test_ties_in_the_sort_keys_do_not_depend_on_the_input_order():
    tie = pd.concat([frame().iloc[:1], frame().iloc[:1].assign(image_features__sharpness=9.0)])
    assert training_hash.content_hash(tie, COLUMNS) == training_hash.content_hash(tie.iloc[::-1], COLUMNS)


def store_with(tmp_path: Path) -> Path:
    db = tmp_path / "mlflow.db"
    conn = sqlite3.connect(db)
    conn.executescript("""
        CREATE TABLE experiments (experiment_id INTEGER, name TEXT);
        CREATE TABLE experiment_tags (key TEXT, value TEXT, experiment_id INTEGER);
        CREATE TABLE runs (run_uuid TEXT, experiment_id INTEGER, name TEXT);
        CREATE TABLE params (key TEXT, value TEXT, run_uuid TEXT);
        CREATE TABLE metrics (key TEXT, value REAL, timestamp INTEGER, run_uuid TEXT);
        CREATE TABLE latest_metrics (key TEXT, value REAL, timestamp INTEGER, run_uuid TEXT);
        CREATE TABLE tags (key TEXT, value TEXT, run_uuid TEXT);
        CREATE TABLE inputs (input_uuid TEXT, destination_id TEXT);
        CREATE TABLE datasets (dataset_uuid TEXT, experiment_id INTEGER);
        INSERT INTO experiments VALUES (1, 'milk10k-run-history'), (2, 'milk10k-training-set-lineage');
        INSERT INTO runs VALUES ('a', 1, 'seed42'), ('b', 2, 'lineage');
        INSERT INTO params VALUES ('lr', '0.001', 'a'), ('rows', '10', 'b');
    """)
    conn.commit()
    conn.close()
    return db


def test_fingerprint_covers_other_experiments_only(tmp_path):
    db = store_with(tmp_path)
    before = log_to_mlflow.fingerprint(db)
    assert before[:2] == (1, 1)
    conn = sqlite3.connect(db)
    conn.execute("INSERT INTO params VALUES ('extra_param', '1', 'b')")  # a lineage run: not covered
    conn.commit()
    assert log_to_mlflow.fingerprint(db) == before
    conn.execute("UPDATE params SET value = '0.01' WHERE run_uuid = 'a'")  # a main-project run: covered
    conn.commit()
    conn.close()
    assert log_to_mlflow.fingerprint(db) != before


def test_run_fields_from_a_manifest():
    snap = {"table": "lake.gold.image_labels", "snapshot_id": 7, "committed_at": "t", "operation": "append", "rows": 3}
    manifest = {
        "content_sha256": "ab" * 32, "hash_format": "ts-hash-v1", "rows": 3, "columns": [["isic_id", "string"]],
        "inputs": {"labels": snap, "features": dict(snap, table="lake.gold.image_features", snapshot_id=8)},
        "feature_views": [{"name": "image_features", "features": [["age_approx", "Int32"]], "entities": ["image"],
                           "ttl_seconds": 0, "source_table": "lake.gold.image_features", "spec_sha256": "cd" * 32,
                           "feast_project": "milk10k"}],
        "retrieval": {"entity_timestamp_column": "event_timestamp", "full_feature_names": True},
        "feast_version": "0.69.0", "registry_last_updated": "t", "data_file": "x.parquet",
    }  # fmt: skip
    tags, params = log_to_mlflow.run_fields(manifest, "ef" * 32, "abc123", True)
    assert tags["iceberg.lake.gold.image_labels.snapshot_id"] == "7"
    assert tags["iceberg.lake.gold.image_features.snapshot_id"] == "8"
    assert tags["content_sha256"] == "ab" * 32 and tags["git.clean"] == "true"
    assert params["feature_view.features"] == "age_approx" and params["features.rows"] == 3
    assert all(len(str(v)) <= 6000 for v in params.values())  # MLflow's param value limit
