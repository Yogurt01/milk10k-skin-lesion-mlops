"""Print the last N records of a Kafka topic, decoded with the schema registry (`make -C dataplatform kafka-tail`).

Runs in PyFlink local mode (own mini cluster, no session slot): the Kafka connector reads the raw key and value bytes
plus partition and offset; avro_wire decodes them. Output: one line per record, newest last, sorted by partition
offset order within the bounded read.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from avro_wire import Decoder  # noqa: E402
from pyflink.table import EnvironmentSettings, TableEnvironment  # noqa: E402


def read_raw(topic: str, bootstrap: str) -> list[tuple]:
    t = TableEnvironment.create(EnvironmentSettings.in_batch_mode())
    t.get_config().set("parallelism.default", "1")
    t.execute_sql(f"""
        CREATE TABLE raw_topic (
          k BYTES, v BYTES,
          `partition` INT METADATA VIRTUAL, `offset` BIGINT METADATA VIRTUAL,
          ts TIMESTAMP_LTZ(3) METADATA FROM 'timestamp'
        ) WITH (
          'connector' = 'kafka', 'topic' = '{topic}', 'properties.bootstrap.servers' = '{bootstrap}',
          'scan.startup.mode' = 'earliest-offset', 'scan.bounded.mode' = 'latest-offset',
          'key.format' = 'raw', 'key.fields' = 'k', 'value.format' = 'raw', 'value.fields-include' = 'EXCEPT_KEY'
        )""")
    query = "SELECT k, v, `partition`, `offset`, DATE_FORMAT(ts, 'yyyy-MM-dd HH:mm:ss.SSS') FROM raw_topic"
    with t.execute_sql(query).collect() as rows:
        return [tuple(row) for row in rows]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--topic", required=True)
    parser.add_argument("--last", type=int, default=5)
    parser.add_argument("--bootstrap", default=os.environ.get("KAFKA_BOOTSTRAP", "kafka:19092"))
    parser.add_argument("--op", default="", help="only CDC events with this __op (c, u, d)")
    args = parser.parse_args()
    rows = read_raw(args.topic, args.bootstrap)
    rows.sort(key=lambda r: (r[4], r[2], r[3]))  # broker timestamp, then partition and offset
    decoder = Decoder()
    decoded = []
    for key, value, partition, offset, _broker_time in rows:
        if value is None:  # tombstone (none with delete.tombstone.handling.mode=rewrite)
            continue
        schema_id, v = decoder.decode(value)
        if not args.op or (isinstance(v, dict) and v.get("__op") == args.op):
            decoded.append((key, schema_id, v, partition, offset))
    shown = decoded[-args.last :] if args.last else []
    selection = f", {len(decoded)} with __op={args.op}" if args.op else ""
    print(f"{args.topic}: {len(rows)} records{selection}, last {len(shown)}:")
    for key, schema_id, v, partition, offset in shown:
        _, k = decoder.decode(key) if key is not None else (None, None)
        print(f"p{partition} o{offset} schema {schema_id} key {json.dumps(k, default=str)}")
        print(f"    {json.dumps(v, default=str)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
