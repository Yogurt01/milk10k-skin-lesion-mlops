"""Freshen latency marker test (make freshen-latency): a clinic change -> online feature, measured end to end.

Per run: pick a random lesion whose online max_diameter_mm is not the marker, UPDATE one of its observations (a
re-examination: diameter_mm = 99.9, observed_at = now()) with the clinic owner account, and take T_commit when the
commit returns. Then poll the online store every 200 ms until lesion_activity:max_diameter_mm of that lesion is 99.9
(T_online). Path: clinic-db -> Debezium -> cdc.clinic.lesion_observations -> Flink window (closes when the watermark
passes its end) -> stream.lesion-activity -> freshen consumer -> Valkey. The writer must run (`make writer`): later
events move the watermark. Then the offline check: the window's row in lake.stream.lesion_activity, and
get_historical_features at window_end (expects the marker) and 1 ms before it (expects an earlier value).
"""

from __future__ import annotations

import argparse
import os
import statistics
import sys
import time

import _repo  # noqa: F401
import lake_env
import pandas as pd
import psycopg

MARKER = 99.9
FEATURE = "lesion_activity:max_diameter_mm"


def online_value(store, lesion_id: str):
    return store.get_online_features(features=[FEATURE], entity_rows=[{"lesion_id": lesion_id}]).to_dict()[
        "max_diameter_mm"
    ][0]


def mark(conn, store) -> tuple[str, float]:
    with conn.cursor() as cur:
        while True:
            cur.execute("SELECT observation_id, lesion_id FROM clinic.lesion_observations ORDER BY random() LIMIT 1")
            observation_id, lesion_id = cur.fetchone()
            if online_value(store, lesion_id) != MARKER:
                break
        cur.execute(
            "UPDATE clinic.lesion_observations SET diameter_mm = %s, observed_at = now() WHERE observation_id = %s",
            (MARKER, observation_id),
        )
    conn.commit()
    return lesion_id, time.time()


def offline_window(lesion_id: str, timeout: float = 30.0):
    """window_end of the marker window in the push table (PyIceberg read, fresh each time)."""
    from pyiceberg.expressions import And, EqualTo

    deadline = time.time() + timeout
    while time.time() < deadline:
        table = lake_env.catalog().load_table("stream.lesion_activity")
        rows = table.scan(row_filter=And(EqualTo("lesion_id", lesion_id), EqualTo("max_diameter_mm", MARKER)))
        frame = rows.to_pandas()
        if len(frame):
            return frame.sort_values("window_end").iloc[-1]
        time.sleep(1)
    return None


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--timeout", type=float, default=600.0, help="seconds to wait for the online value")
    args = parser.parse_args()
    store = lake_env.store()
    conn = psycopg.connect(
        host="clinic-db", dbname="clinic", user=os.environ["CLINIC_DB_USER"], password=os.environ["CLINIC_DB_PASSWORD"]
    )
    latencies, offline_ok = [], 0
    for run in range(1, args.runs + 1):
        lesion_id, committed = mark(conn, store)
        print(f"run {run}: marker {MARKER} committed for {lesion_id}; polling the online store", flush=True)
        value = None
        while time.time() - committed < args.timeout:
            value = online_value(store, lesion_id)
            if value == MARKER:
                break
            time.sleep(0.2)
        if value != MARKER:
            print(f"run {run}: no online change within {args.timeout:.0f} s", flush=True)
            continue
        latency = time.time() - committed
        latencies.append(latency)
        print(f"run {run}: online max_diameter_mm = {value} after {latency:.1f} s (commit -> online)", flush=True)
        row = offline_window(lesion_id)
        if row is None:
            print(f"run {run}: marker window not found in lake.stream.lesion_activity", flush=True)
            continue
        window_end = pd.Timestamp(row["window_end"]).tz_convert("UTC")
        entity_df = pd.DataFrame(
            {"lesion_id": [lesion_id, lesion_id], "event_timestamp": [window_end, window_end - pd.Timedelta("1ms")]}
        )
        hist = store.get_historical_features(entity_df=entity_df, features=[FEATURE]).to_df()
        hist = hist.sort_values("event_timestamp")
        before, at = hist["max_diameter_mm"].tolist()
        good = at == MARKER and before != MARKER
        offline_ok += good
        print(
            f"run {run}: offline row window {row['window_start']} - {row['window_end']} n_examinations"
            f" {row['n_examinations']}; historical at window_end = {at}, 1 ms before = {before}:"
            f" {'ok' if good else 'MISMATCH'}",
            flush=True,
        )
    if latencies:
        print(
            f"latency commit -> online over {len(latencies)} runs: min {min(latencies):.1f} s, median"
            f" {statistics.median(latencies):.1f} s, max {max(latencies):.1f} s;"
            f" offline checks ok {offline_ok}/{args.runs}"
        )
    return 0 if len(latencies) == args.runs and offline_ok == args.runs else 1


if __name__ == "__main__":
    sys.exit(main())
