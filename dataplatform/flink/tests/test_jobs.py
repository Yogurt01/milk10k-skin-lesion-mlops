"""PyFlink unit tests of the stream jobs (`make -C dataplatform test-flink`: Flink test image, local mini cluster, no
network). The full path through Kafka and the registry, with late events, is the replay test (replay.sh)."""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "jobs"))
import window_model as wm  # noqa: E402
from common import OBSERVATION_COLUMNS, event_time, interval  # noqa: E402
from pyflink.common import Row  # noqa: E402
from pyflink.table import EnvironmentSettings, TableEnvironment  # noqa: E402


@pytest.fixture(scope="module")
def t():
    env = TableEnvironment.create(EnvironmentSettings.in_batch_mode())
    env.get_config().set("table.local-time-zone", "UTC")
    env.get_config().set("parallelism.default", "1")
    return env


def scalar(t, expression: str) -> str:
    return list(t.execute_sql(f"SELECT CAST({expression} AS STRING)").collect())[0][0]


@pytest.mark.parametrize(
    "text,expected",
    [
        ("2026-12-19T10:00:01.234000Z", "2026-12-19 10:00:01.234"),
        ("2026-12-19T10:00:01Z", "2026-12-19 10:00:01.000"),
    ],
)
def test_event_time_parses_debezium_timestamps(t, text, expected):
    assert scalar(t, event_time(f"'{text}'")) == expected


@pytest.mark.parametrize(
    "ms,expected",
    [
        (300_000, "2026-12-19 09:55:00.000"),
        (15_250, "2026-12-19 09:59:44.750"),
        (90_000_000, "2026-12-18 09:00:00.000"),
    ],
)
def test_interval_literal(t, ms, expected):
    assert scalar(t, f"TIMESTAMP '2026-12-19 10:00:00.000' - {interval(ms)}") == expected


def test_lesion_query_matches_reference_model(t, tmp_path):
    """The Table API job's query (window TVF, counts, hash in SQL) equals window_model on in-order events."""
    from lesion_activity import window_query

    rows = [
        (1, "IL_1", "c", "2026-12-19T10:01:00Z", 4.0, False),
        (1, "IL_1", "u", "2026-12-19T10:04:30.5Z", 4.25, True),
        (2, "IL_2", "c", "2026-12-19T10:02:00Z", 7.0, False),
        (2, "IL_2", "d", "2026-12-19T10:03:00Z", 9.0, True),
        (1, "IL_1", "u", "2026-12-19T10:05:00Z", 4.5, False),
    ]
    (tmp_path / "obs.csv").write_text(
        "".join(
            f"{o},1,{lesion},ISIC_1,{d},false,{str(b).lower()},false,{ts},synthetic,{op},0,false\n"
            for o, lesion, op, ts, d, b in rows
        )
    )
    t.execute_sql(f"""
        CREATE TEMPORARY TABLE obs ({OBSERVATION_COLUMNS}, event_ts AS {event_time("observed_at")},
          WATERMARK FOR event_ts AS event_ts - {interval(60_000)})
        WITH ('connector' = 'filesystem', 'path' = '{tmp_path / "obs.csv"}', 'format' = 'csv')""")
    got = {
        (r[0], r[1].minute): (r[3], r[4], r[5], r[6], r[7], r[11])
        for r in t.execute_sql(window_query("obs", 5 * 60_000, "unit")).collect()
    }
    events = [
        {"lesion_id": lesion, "__op": op, "diameter_mm": d, "bleeding": b, "minute": int(ts[14:16])}
        for _, lesion, op, ts, d, b in rows
    ]
    windows, _ = wm.assign(events, lambda e: e["lesion_id"], lambda e: e["minute"] * 60_000, 5 * 60_000, 60_000)
    want = {}
    for (lesion, start), group in windows.items():
        f = wm.lesion_features(group)
        if f["n_examinations"]:
            want[(lesion, start // 60_000)] = (*f.values(), wm.record_hash(*f.values()))
    assert got == want
    assert got[("IL_1", 0)][:5] == (2, 1, 1, 4.25, True)


def test_patient_window_function():
    from patient_visits import PatientVisits

    def visit(op, ms):
        return Row(
            visit_id=1,
            patient_id="PT_1",
            op=op,
            source_ts_ms=0,
            event_ts=SimpleNamespace(seconds=ms // 1000, nanos=(ms % 1000) * 1_000_000),
        )

    context = SimpleNamespace(window=lambda: SimpleNamespace(start=0, end=300_000))
    elements = [visit("c", 60_000), visit("d", 90_000), visit("c", 150_500)]
    (row,) = PatientVisits().process("PT_1", context, elements)
    assert (row[0], row[1], row[2], row[3], row[4], row[5]) == ("PT_1", 0, 300_000, 2, 1, 1.508)
    assert row[7] == wm.record_hash(2, 1, 1.508)
