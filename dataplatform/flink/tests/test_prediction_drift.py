"""The prediction drift job's query (`make -C dataplatform test-flink`, local mini cluster): HOP windows of 5 minutes
sliding every minute, counts and shares per class, and the smoothed PSI in SQL against the same measure in Python."""

from __future__ import annotations

import random
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "jobs"))
import prediction_drift as pd_job  # noqa: E402
from common import event_time  # noqa: E402
from pyflink.table import EnvironmentSettings, TableEnvironment  # noqa: E402

# The committed reference counts (reference/prediction_reference.csv; host tests check that file).
REFERENCE = {"BCC": 2579, "NV": 918, "SCCKA": 484, "MEL": 339, "BKL": 322, "AKIEC": 319, "DF": 92, "INF": 78,
             "VASC": 63, "BEN_OTH": 40, "MAL_OTH": 6}  # fmt: skip


@pytest.fixture(scope="module")
def t():
    env = TableEnvironment.create(EnvironmentSettings.in_batch_mode())
    env.get_config().set("table.local-time-zone", "UTC")
    env.get_config().set("parallelism.default", "1")
    return env


def events(n: int, start_minute: int, minutes: int, weights: dict[str, float], seed: int) -> list[tuple]:
    rng = random.Random(seed)
    names, w = list(weights), list(weights.values())
    out = []
    for i in range(n):
        second = start_minute * 60 + (i * minutes * 60) // n
        out.append((rng.choices(names, w)[0], rng.random(), f"2026-12-25T10:{second // 60:02d}:{second % 60:02d}.000Z"))
    return out


def test_windows_counts_and_psi_match_python(t, tmp_path):
    like_reference = events(300, 0, 5, {c: REFERENCE[c] for c in pd_job.CLASSES}, seed=1)  # 10:00-10:05
    shifted = events(60, 5, 2, {"NV": 0.7, "BKL": 0.2, "MEL": 0.1}, seed=2)  # 10:05-10:07, few events
    rows = like_reference + shifted
    (tmp_path / "events.csv").write_text(
        "".join(f"1,e{i},{ts},m,1.0,{dx},{p!r},true\n" for i, (dx, p, ts) in enumerate(rows))
    )
    t.execute_sql(f"""
        CREATE TEMPORARY TABLE ev ({pd_job.EVENT_COLUMNS}, event_ts AS {event_time("event_time")},
          WATERMARK FOR event_ts AS event_ts - INTERVAL '30' SECOND)
        WITH ('connector' = 'filesystem', 'path' = '{tmp_path / "events.csv"}', 'format' = 'csv')""")
    got = {r[0].minute + 60 * (r[0].hour - 10): r for r in t.execute_sql(pd_job.drift_query("ev", REFERENCE)).collect()}

    minute = {i: int(ts[14:16]) for i, (_, _, ts) in enumerate(rows)}
    for start in range(-4, 7):  # every window that holds an event
        inside = [i for i in range(len(rows)) if start <= minute[i] < start + 5]
        if not inside:
            assert start not in got
            continue
        counts = {c: sum(rows[i][0] == c for i in inside) for c in pd_job.CLASSES}
        row = got[start]
        n = len(inside)
        assert row[2] == n
        assert [row[3 + k] for k in range(11)] == [counts[c] for c in pd_job.CLASSES]
        assert [row[14 + k] for k in range(11)] == pytest.approx([counts[c] / n for c in pd_job.CLASSES])
        assert row[25] == pytest.approx(sum(rows[i][1] for i in inside) / n)
        if n < pd_job.MIN_EVENTS:
            assert row[26] is None
        else:
            assert row[26] == pytest.approx(pd_job.psi(counts, REFERENCE), rel=1e-12)
    full = got[0]  # 10:00-10:05: 300 events drawn from the reference mix
    assert full[2] == 300 and full[26] < 0.1
    mixed = got[2]  # 10:02-10:07: 180 of the reference mix + 60 shifted
    assert mixed[26] > full[26]


def test_psi_is_zero_for_the_reference_itself_and_finite_for_an_empty_class():
    assert pd_job.psi(REFERENCE, REFERENCE) == pytest.approx(0.0, abs=1e-15)
    only_nv = dict.fromkeys(pd_job.CLASSES, 0) | {"NV": 300}
    assert 0.25 < pd_job.psi(only_nv, REFERENCE) < float("inf")
