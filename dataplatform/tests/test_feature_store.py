"""Host tests of the feature store code (no Kafka, lake or Valkey): the freshen consumer's decoding and push frame,
the PyIceberg settings, and the feature definitions. Design: docs/feature-store-design.md."""

from __future__ import annotations

import io
import struct
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

fastavro = pytest.importorskip("fastavro")  # group feast (host environment); not in the Spark job image
pd = pytest.importorskip("pandas")

REPO = Path(__file__).resolve().parents[1] / "feature_repo"
sys.path[:0] = [str(REPO), str(REPO / "jobs")]
import activity  # noqa: E402

# The value schema Flink registers for stream.lesion-activity (avro-confluent, nullable fields, timestamp-millis).
SCHEMA = {
    "type": "record",
    "name": "record",
    "namespace": "org.apache.flink.avro.generated",
    "fields": [
        {"name": "lesion_id", "type": "string"},
        *[{"name": n, "type": ["null", {"type": "long", "logicalType": "timestamp-millis"}], "default": None}
          for n in ("window_start", "window_end")],
        *[{"name": n, "type": ["null", "long"], "default": None}
          for n in ("n_examinations", "n_first_examinations", "n_reexaminations")],
        {"name": "max_diameter_mm", "type": ["null", "double"], "default": None},
        {"name": "any_bleeding", "type": ["null", "boolean"], "default": None},
        *[{"name": n, "type": ["null", {"type": "long", "logicalType": "timestamp-millis"}], "default": None}
          for n in ("event_timestamp", "ingested_at")],
        {"name": "ingest_run_id", "type": ["null", "string"], "default": None},
        {"name": "record_hash", "type": ["null", "string"], "default": None},
    ],
}  # fmt: skip
END = datetime(2026, 12, 21, 17, 40, tzinfo=UTC)


def record(lesion_id="IL_0000001", end=END, n=2, diameter=9.9):
    return {
        "lesion_id": lesion_id, "window_start": end - timedelta(minutes=1), "window_end": end,
        "n_examinations": n, "n_first_examinations": 1, "n_reexaminations": n - 1, "max_diameter_mm": diameter,
        "any_bleeding": False, "event_timestamp": end, "ingested_at": end + timedelta(seconds=9),
        "ingest_run_id": "stream-lesion-activity-test", "record_hash": f"h{n}{diameter}",
    }  # fmt: skip


def wire(value: dict, schema_id: int = 7) -> bytes:
    body = io.BytesIO()
    fastavro.schemaless_writer(body, fastavro.parse_schema(SCHEMA), value)
    return b"\x00" + struct.pack(">I", schema_id) + body.getvalue()


def test_decoder_reads_the_wire_format_and_caches_the_schema_per_id():
    calls = []
    decoder = activity.Decoder(fetch=lambda schema_id: calls.append(schema_id) or SCHEMA)
    first, second = decoder.decode(wire(record())), decoder.decode(wire(record(n=3)))
    assert first["lesion_id"] == "IL_0000001" and second["n_examinations"] == 3
    assert first["window_end"] == END
    assert calls == [7]
    with pytest.raises(ValueError):
        decoder.decode(b"plain text")


def test_push_frame_has_the_table_columns_and_types():
    now = datetime(2026, 12, 21, 17, 41, 5, tzinfo=UTC)
    frame = activity.push_frame([record(), record("IL_0000002", n=1, diameter=4.0)], ingested_at=now)
    assert list(frame.columns) == activity.COLUMNS
    assert all(str(frame[c].dtype) == "datetime64[ns, UTC]" for c in activity.TIMESTAMPS)
    assert {str(frame[c].dtype) for c in activity.COUNTS} == {"int64"}
    assert str(frame["max_diameter_mm"].dtype) == "float64" and str(frame["any_bleeding"].dtype) == "bool"
    assert (frame["ingested_at"] == pd.Timestamp(now)).all()  # the consumer's write time, not Flink's
    assert (frame["event_timestamp"] == frame["window_end"]).all()


def test_naive_timestamps_are_taken_as_utc():
    naive = {**record(), "window_end": END.replace(tzinfo=None), "event_timestamp": END.replace(tzinfo=None)}
    frame = activity.push_frame([naive], ingested_at=END)
    assert frame["window_end"].iloc[0] == pd.Timestamp(END)


def test_latest_window_per_lesion_is_what_the_online_store_keeps():
    frame = activity.push_frame(
        [record(n=5, end=END), record(n=1, end=END - timedelta(minutes=1)), record("IL_0000002", n=2)],
        ingested_at=END,
    )
    latest = activity.latest_per_lesion(frame).set_index("lesion_id")
    assert latest.loc["IL_0000001", "n_examinations"] == 5 and latest.loc["IL_0000002", "n_examinations"] == 2


def test_pyiceberg_settings_quote_the_password_and_keep_existing_values():
    import lake_env

    env = {"CATALOG_DB_USER": "lake", "CATALOG_DB_PASSWORD": "p@ss/w:rd", "AWS_ACCESS_KEY_ID": "k",
           "AWS_SECRET_ACCESS_KEY": "s", "PYICEBERG_CATALOG__LAKE__S3__REGION": "kept"}  # fmt: skip
    lake_env.configure(env)
    assert (
        env["PYICEBERG_CATALOG__LAKE__URI"]
        == "postgresql+psycopg://lake:p%40ss%2Fw%3Ard@catalog-db:5432/iceberg_catalog"
    )
    assert env["PYICEBERG_CATALOG__LAKE__TYPE"] == "sql"
    assert env["PYICEBERG_CATALOG__LAKE__S3__REGION"] == "kept"
    assert env["PYICEBERG_DOWNCAST_NS_TIMESTAMP_TO_US_ON_WRITE"] == "true"


def test_feature_store_yaml_holds_no_credential_value():
    text = (REPO / "feature_store.yaml").read_text()
    for name in ("FEAST_REGISTRY_DB_USER", "FEAST_REGISTRY_DB_PASSWORD", "CATALOG_DB_PASSWORD", "VALKEY_PASSWORD"):
        assert "${" + name + "}" in text
    assert "registry_type: sql" in text and "type: redis" in text and "type: spark" in text
    assert 'cache-enabled: "false"' in text  # no stale table metadata after a push


def test_definitions_ttls_sources_and_no_labels():
    pytest.importorskip("feast")
    import gold_views
    import stream_views

    gold = [gold_views.image_features, gold_views.lesion_features, gold_views.patient_features]
    assert all(view.ttl == timedelta(0) for view in gold)
    tables = {f"lake.gold.{t}" for t in ("image_features", "lesion_features", "patient_features")}
    assert {view.batch_source.table for view in gold} == tables
    assert all(view.batch_source.created_timestamp_column == "ingested_at" for view in gold)
    activity_view = stream_views.lesion_activity
    assert activity_view.ttl == timedelta(days=1)
    assert activity_view.stream_source.name == "lesion_activity_push"
    assert (
        activity_view.batch_source.catalog_type == "sql"
        and activity_view.batch_source.iceberg_table == "lesion_activity"
    )
    assert {f.name for f in activity_view.features} <= set(activity.COLUMNS)
    names = [f.name for view in [*gold, activity_view] for f in view.features]
    assert not [n for n in names if "diagnos" in n or "malignant" in n]


def test_feast_secrets_group_fills_only_the_feature_store_names():
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
    import airflow_secrets

    filled, added = airflow_secrets.fill(
        "FEAST_REGISTRY_DB_USER=\nVALKEY_PASSWORD=keep\n", airflow_secrets.FEAST_GENERATORS
    )
    values = dict(line.split("=", 1) for line in filled.splitlines())
    assert added == ["FEAST_REGISTRY_DB_USER", "FEAST_REGISTRY_DB_PASSWORD"]
    assert values["FEAST_REGISTRY_DB_USER"] == "feast" and values["VALKEY_PASSWORD"] == "keep"
    assert len(values["FEAST_REGISTRY_DB_PASSWORD"]) == 48


def test_online_scope_skips_windows_older_than_the_online_store():
    since = datetime(2026, 12, 25, 8, 0, tzinfo=UTC)
    latest = pd.DataFrame({
        "lesion_id": ["IL_1", "IL_2", "IL_3"],
        "appended_at": pd.to_datetime([since - timedelta(days=4), since, since + timedelta(seconds=90)], utc=True),
    })  # fmt: skip
    compared, skipped = activity.online_scope(latest, since)
    assert list(compared["lesion_id"]) == ["IL_2", "IL_3"]  # at or after the start: must be online
    assert list(skipped["lesion_id"]) == ["IL_1"]  # pushed before a restart: may be missing online
    assert activity.online_scope(latest, since - timedelta(days=5))[1].empty  # store older than every window
