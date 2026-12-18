"""Replay test, step 1: write replay_events.json in arrival order as Avro (registry) to the 1-partition test topics.

The records have the columns of Debezium's flattened events that the jobs read; the missing ones are NULL.
PyFlink local mode, parallelism 1, so the arrival order is the topic order.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "jobs"))
from common import OBSERVATION_COLUMNS, VISIT_COLUMNS  # noqa: E402
from pyflink.table import EnvironmentSettings, TableEnvironment  # noqa: E402

BOOTSTRAP = os.environ.get("KAFKA_BOOTSTRAP", "kafka:19092")
REGISTRY = os.environ.get("REGISTRY_URL", "http://schema-registry:8080/apis/ccompat/v7")
TOPICS = {"observations": "test.cdc.clinic.lesion_observations", "visits": "test.cdc.clinic.visits"}


def literal(value, kind: str) -> str:
    if value is None:
        return f"CAST(NULL AS {kind})"
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, int | float):
        return repr(value)
    return "'" + str(value).replace("'", "''") + "'"


def column_types(columns: str) -> list[tuple[str, str]]:
    return [tuple(part.strip().split()[:2]) for part in columns.strip().split(",")]


def main() -> int:
    events = json.loads((HERE / "replay_events.json").read_text())
    t = TableEnvironment.create(EnvironmentSettings.in_streaming_mode())
    t.get_config().set("parallelism.default", "1")
    for name, columns in (("observations", OBSERVATION_COLUMNS), ("visits", VISIT_COLUMNS)):
        topic = TOPICS[name]
        t.execute_sql(f"""
            CREATE TABLE {name} ({columns}) WITH (
              'connector' = 'kafka', 'topic' = '{topic}', 'properties.bootstrap.servers' = '{BOOTSTRAP}',
              'format' = 'avro-confluent', 'avro-confluent.url' = '{REGISTRY}',
              'avro-confluent.subject' = '{topic}-value'
            )""")
        types = column_types(columns)
        rows = []
        for event in events[name]:
            row = dict(event, data_origin="synthetic", __source_ts_ms=0)
            row["__deleted"] = "true" if event["__op"] == "d" else "false"
            rows.append("(" + ", ".join(literal(row.get(column), kind) for column, kind in types) + ")")
        t.execute_sql(f"INSERT INTO {name} VALUES {', '.join(rows)}").wait()
        print(f"replay: {len(rows)} events -> {topic}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
