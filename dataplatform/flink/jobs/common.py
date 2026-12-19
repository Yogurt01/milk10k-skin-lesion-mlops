"""Shared parts of the stream jobs: arguments, CDC source tables and Avro sink tables (docs/stream-design.md, s. 7).

Sources read Debezium's flattened events (ExtractNewRecordState: the row plus __op, __source_ts_ms, __deleted) in the
Confluent wire format through the registry. Event time is the source column (observed_at, visit_at), parsed from
Debezium's ISO-8601 string, as TIMESTAMP_LTZ(3) (PyFlink's coders cannot carry TIMESTAMP(3) into Python). Watermarks
are emitted after every record (`on-event`: deterministic replays) and idle partitions stop holding them back after
30 s. The session time zone is UTC, so every TIMESTAMP(3) in the outputs is UTC.
"""

from __future__ import annotations

import argparse
from datetime import UTC, datetime

from window_model import duration_ms

REGISTRY = "http://schema-registry:8080/apis/ccompat/v7"
BOOTSTRAP = "kafka:19092"

VISIT_COLUMNS = """
  visit_id BIGINT, patient_id STRING, visit_at STRING, visit_type STRING, data_origin STRING,
  __op STRING, __source_ts_ms BIGINT, __deleted STRING"""
OBSERVATION_COLUMNS = """
  observation_id BIGINT, visit_id BIGINT, lesion_id STRING, isic_id STRING, diameter_mm DOUBLE, itch BOOLEAN,
  bleeding BOOLEAN, changed_recently BOOLEAN, observed_at STRING, data_origin STRING,
  __op STRING, __source_ts_ms BIGINT, __deleted STRING"""


def parse_args(description: str, defaults: dict) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=description)
    parser.add_argument("--window", default="5m", help="tumbling window size, e.g. 5m, 1m")
    parser.add_argument("--watermark", default="1m", help="watermark delay (bounded out-of-orderness)")
    parser.add_argument("--bootstrap", default=BOOTSTRAP)
    parser.add_argument("--registry", default=REGISTRY)
    parser.add_argument("--bounded", action="store_true", help="read from the start to the current end, then stop")
    parser.add_argument("--run-id", default=None, help="ingest_run_id (default: stream-<job>-<start time>)")
    for name, value in defaults.items():
        parser.add_argument(f"--{name}", default=value)
    args = parser.parse_args()
    args.window_ms, args.watermark_ms = duration_ms(args.window), duration_ms(args.watermark)
    args.run_id = args.run_id or f"stream-{defaults['job']}-{datetime.now(UTC):%Y%m%dT%H%M%SZ}"
    return args


def source_options(args, topic: str, group: str) -> str:
    startup = (
        "'scan.startup.mode' = 'earliest-offset', 'scan.bounded.mode' = 'latest-offset'"
        if args.bounded
        else "'scan.startup.mode' = 'group-offsets', 'properties.auto.offset.reset' = 'earliest'"
    )
    return f"""
      'connector' = 'kafka', 'topic' = '{topic}', 'properties.bootstrap.servers' = '{args.bootstrap}',
      'properties.group.id' = '{group}', {startup},
      'scan.watermark.emit.strategy' = 'on-event', 'scan.watermark.idle-timeout' = '30 s',
      'format' = 'avro-confluent', 'avro-confluent.url' = '{args.registry}'"""


def interval(ms: int) -> str:
    """Milliseconds as a SQL DAY TO SECOND(3) literal ('0 00:05:00.000'); Flink rejects SECOND with a leading
    precision above the default 2 digits, so 300 seconds cannot be written as INTERVAL '300' SECOND."""
    days, rest = divmod(ms, 86_400_000)
    hours, rest = divmod(rest, 3_600_000)
    minutes, rest = divmod(rest, 60_000)
    seconds, millis = divmod(rest, 1000)
    return f"INTERVAL '{days} {hours:02d}:{minutes:02d}:{seconds:02d}.{millis:03d}' DAY TO SECOND(3)"


def event_time(column: str) -> str:
    """Debezium ZonedTimestamp text ('2026-12-19T10:00:01.234000Z') -> TIMESTAMP_LTZ(3) (session time zone UTC)."""
    return f"CAST(CAST(REPLACE(REPLACE({column}, 'T', ' '), 'Z', '') AS TIMESTAMP(3)) AS TIMESTAMP_LTZ(3))"


def create_source(t, name: str, columns: str, time_column: str, args, topic: str, group: str) -> None:
    t.execute_sql(f"""
        CREATE TABLE {name} ({columns},
          event_ts AS {event_time(time_column)},
          WATERMARK FOR event_ts AS event_ts - {interval(args.watermark_ms)}
        ) WITH ({source_options(args, topic, group)})""")


def create_sink(t, name: str, columns: str, args, topic: str, key: str | None) -> None:
    key_options = f"'key.format' = 'raw', 'key.fields' = '{key}'," if key else ""
    t.execute_sql(f"""
        CREATE TABLE {name} ({columns}) WITH (
          'connector' = 'kafka', 'topic' = '{topic}', 'properties.bootstrap.servers' = '{args.bootstrap}',
          {key_options}
          'value.format' = 'avro-confluent', 'value.avro-confluent.url' = '{args.registry}',
          'value.avro-confluent.subject' = '{topic}-value', 'sink.delivery-guarantee' = 'at-least-once'
        )""")


def configure(t, args) -> None:
    config = t.get_config()
    config.set("table.local-time-zone", "UTC")
    config.set("pipeline.name", args.run_id)
    if args.bounded:  # test runs: one task per operator, and a failure fails the run instead of restarting
        config.set("parallelism.default", "1")
        config.set("restart-strategy.type", "none")
