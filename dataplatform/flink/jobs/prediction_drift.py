"""Table API job: the predicted class distribution per window and its PSI against a reference (extensions §2.4).

Input: the API's JSON prediction events (topic serving.prediction-events, one partition), event time event_time,
watermark 30 s. Window: HOP of 5 minutes sliding every minute, so one row per minute over the last 5 minutes.
Output (JSON, topic serving.prediction-drift): window_start, window_end, events, a count and a share per class, the mean
P(malignant), and psi = sum over the 11 classes of (p - q) * ln(p / q), with p the window's shares and q the reference
shares, both smoothed by 0.5 per class before normalising; psi is NULL below MIN_EVENTS events. Pure SQL: no Python
UDF, so the TaskManager starts no Python worker. The reference counts are read from reference/prediction_reference.csv
by this driver and inlined as constants.

    flink run -d -pyfs jobs -py jobs/prediction_drift.py [--from-earliest]
"""

from __future__ import annotations

import argparse
import csv
import sys
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import event_time, interval  # noqa: E402

CLASSES = ("AKIEC", "BCC", "BEN_OTH", "BKL", "DF", "INF", "MAL_OTH", "MEL", "NV", "SCCKA", "VASC")
SMOOTHING = 0.5
MIN_EVENTS = 100
EVENT_COLUMNS = """
  schema_version INT, event_id STRING, event_time STRING, model STRING, model_version STRING, diagnosis STRING,
  p_malignant DOUBLE, clinical_image_used BOOLEAN"""
OUTPUT_COLUMNS = ", ".join(
    ["window_start TIMESTAMP(3)", "window_end TIMESTAMP(3)", "events BIGINT"]
    + [f"count_{c} BIGINT" for c in CLASSES]
    + [f"share_{c} DOUBLE" for c in CLASSES]
    + ["mean_p_malignant DOUBLE", "psi DOUBLE"]
)


def read_reference(path: Path) -> dict[str, int]:
    """{class: count} from reference/prediction_reference.csv (comment lines skipped)."""
    lines = [line for line in path.read_text().splitlines() if not line.startswith("#")]
    counts = {row["class"]: int(row["count"]) for row in csv.DictReader(lines)}
    if set(counts) != set(CLASSES):
        raise ValueError(f"reference classes {sorted(counts)} != {sorted(CLASSES)}")
    return counts


def smoothed(counts: dict[str, int | float]) -> dict[str, float]:
    total = sum(counts.values()) + SMOOTHING * len(CLASSES)
    return {c: (counts[c] + SMOOTHING) / total for c in CLASSES}


def psi(window: dict[str, int], reference: dict[str, int]) -> float:
    """The same measure in Python (tests compare it with the SQL)."""
    import math

    p, q = smoothed(window), smoothed(reference)
    return sum((p[c] - q[c]) * math.log(p[c] / q[c]) for c in CLASSES)


def drift_query(source: str, reference: dict[str, int], hop_ms: int = 60_000, size_ms: int = 300_000) -> str:
    """The job's query over `source` (a table with EVENT_COLUMNS and the rowtime event_ts)."""
    q = smoothed(reference)
    denominator = f"(CAST(events AS DOUBLE) + {SMOOTHING * len(CLASSES)!r})"
    terms = []
    for c in CLASSES:
        p = f"((CAST(count_{c} AS DOUBLE) + {SMOOTHING!r}) / {denominator})"
        terms.append(f"({p} - {q[c]!r}) * LN({p} / {q[c]!r})")
    counts = ",\n".join(f"COUNT(*) FILTER (WHERE diagnosis = '{c}') AS count_{c}" for c in CLASSES)
    shares = ", ".join(f"CAST(count_{c} AS DOUBLE) / events AS share_{c}" for c in CLASSES)
    return f"""
        SELECT CAST(window_start AS TIMESTAMP(3)) AS window_start, CAST(window_end AS TIMESTAMP(3)) AS window_end,
               events, {", ".join(f"count_{c}" for c in CLASSES)}, {shares}, mean_p_malignant,
               CASE WHEN events < {MIN_EVENTS} THEN CAST(NULL AS DOUBLE) ELSE {" + ".join(terms)} END AS psi
        FROM (
          SELECT window_start, window_end, COUNT(*) AS events, {counts}, AVG(p_malignant) AS mean_p_malignant
          FROM TABLE(HOP(TABLE {source}, DESCRIPTOR(event_ts), {interval(hop_ms)}, {interval(size_ms)}))
          GROUP BY window_start, window_end
        )"""


def main() -> int:
    from pyflink.table import EnvironmentSettings, TableEnvironment

    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--bootstrap", default="kafka:19092")
    parser.add_argument("--source-topic", default="serving.prediction-events")
    parser.add_argument("--output-topic", default="serving.prediction-drift")
    parser.add_argument("--group-id", default="flink-prediction-drift")
    parser.add_argument("--reference", type=Path, default=Path("/opt/dataplatform/reference/prediction_reference.csv"))
    parser.add_argument("--from-earliest", action="store_true", help="replay variant: read the topic from the start")
    args = parser.parse_args()
    reference = read_reference(args.reference)
    run_id = f"stream-prediction-drift-{datetime.now(UTC):%Y%m%dT%H%M%SZ}"

    t = TableEnvironment.create(EnvironmentSettings.in_streaming_mode())
    t.get_config().set("table.local-time-zone", "UTC")
    t.get_config().set("pipeline.name", run_id)
    t.get_config().set("parallelism.default", "1")
    startup = "'scan.startup.mode' = 'earliest-offset'" if args.from_earliest else (
        "'scan.startup.mode' = 'group-offsets', 'properties.auto.offset.reset' = 'earliest'")  # fmt: skip
    t.execute_sql(f"""
        CREATE TABLE events ({EVENT_COLUMNS},
          event_ts AS {event_time("event_time")},
          WATERMARK FOR event_ts AS event_ts - INTERVAL '30' SECOND
        ) WITH (
          'connector' = 'kafka', 'topic' = '{args.source_topic}', 'properties.bootstrap.servers' = '{args.bootstrap}',
          'properties.group.id' = '{args.group_id}', {startup}, 'scan.watermark.emit.strategy' = 'on-event',
          'format' = 'json', 'json.ignore-parse-errors' = 'true', 'json.fail-on-missing-field' = 'false'
        )""")
    t.execute_sql(f"""
        CREATE TABLE drift ({OUTPUT_COLUMNS}) WITH (
          'connector' = 'kafka', 'topic' = '{args.output_topic}', 'properties.bootstrap.servers' = '{args.bootstrap}',
          'format' = 'json', 'json.timestamp-format.standard' = 'ISO-8601', 'sink.delivery-guarantee' = 'at-least-once'
        )""")
    t.execute_sql(f"INSERT INTO drift {drift_query('events', reference)}")
    print(f"submitted {run_id}: hop 1 min, window 5 min, watermark 30 s, {args.source_topic} -> {args.output_topic}",
          flush=True)  # fmt: skip
    return 0


if __name__ == "__main__":
    sys.exit(main())
