"""The push target of the stream feature view, lake.stream.lesion_activity (spark-submit in the Feast image).

    push_table.py create                      CREATE NAMESPACE / TABLE IF NOT EXISTS (make feast-apply runs it first)
    push_table.py recreate                    drop and create it again (empty), for a fresh demo
    push_table.py stats                       snapshots, data files, rows, distinct windows (make feast-snapshots)
    push_table.py compact [--older-than-minutes N] [--retain-last K]
                                              rewrite small files, then expire snapshots older than N minutes,
                                              keeping at least K (make feast-compact)

Each push batch of the freshen consumer is one Iceberg append (one snapshot, one small data file), so
the table needs this upkeep. Columns: the Flink output of stream-design §7 plus ingested_at = the consumer's write
time (the lake convention).
"""

from __future__ import annotations

import argparse
import sys
from datetime import UTC, datetime, timedelta

import _repo  # noqa: F401
from lake_session import lake_session

TABLE = "lake.stream.lesion_activity"
# Not partitioned: PyIceberg 0.12 needs the optional pyiceberg-core package for partition transforms such as days(), and
# Feast's retrieval of an IcebergSource reads the whole table anyway (docs/feature-store-design.md, section 8).
# lesion_id stays nullable: Feast turns the push DataFrame into an Arrow table whose fields are all nullable, and
# PyIceberg refuses an append of an optional field into a required one. Flink never emits a null key.
DDL = f"""CREATE TABLE IF NOT EXISTS {TABLE} (
  lesion_id STRING, window_start TIMESTAMP, window_end TIMESTAMP,
  n_examinations BIGINT, n_first_examinations BIGINT, n_reexaminations BIGINT, max_diameter_mm DOUBLE,
  any_bleeding BOOLEAN, event_timestamp TIMESTAMP, ingested_at TIMESTAMP, ingest_run_id STRING, record_hash STRING
) USING iceberg
TBLPROPERTIES ('format-version' = '2', 'write.metadata.delete-after-commit.enabled' = 'true',
               'write.metadata.previous-versions-max' = '20')"""


def stats(spark) -> dict:
    row = spark.sql(f"""SELECT
        (SELECT count(*) FROM {TABLE}.snapshots) AS snapshots,
        (SELECT count(*) FROM {TABLE}.files) AS data_files,
        (SELECT count(*) FROM {TABLE}) AS rows,
        (SELECT count(DISTINCT lesion_id, window_end, record_hash) FROM {TABLE}) AS distinct_windows""").first()
    return row.asDict()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("action", choices=["create", "recreate", "stats", "compact"])
    parser.add_argument("--older-than-minutes", type=int, default=60)
    parser.add_argument("--retain-last", type=int, default=5)
    args = parser.parse_args()
    spark = lake_session(f"push-table-{args.action}")
    spark.sparkContext.setLogLevel("ERROR")  # the procedures log a caught lookup of "stream" as a catalog at WARN
    if args.action in ("create", "recreate"):
        if args.action == "recreate":
            spark.sql(f"DROP TABLE IF EXISTS {TABLE} PURGE")
        spark.sql("CREATE NAMESPACE IF NOT EXISTS lake.stream")
        spark.sql(DDL)
        print(f"{TABLE} ready: {stats(spark)}")
    elif args.action == "stats":
        print(f"{TABLE}: {stats(spark)}")
    else:
        before = stats(spark)
        # procedure arguments must be literals: the cutoff is computed here (UTC, the session time zone)
        cutoff = datetime.now(UTC) - timedelta(minutes=args.older_than_minutes)
        rewritten = spark.sql(
            "CALL lake.system.rewrite_data_files(table => 'stream.lesion_activity', "
            "options => map('min-input-files', '2'))"
        ).first()
        expired = spark.sql(
            f"CALL lake.system.expire_snapshots(table => 'stream.lesion_activity', "
            f"older_than => TIMESTAMP '{cutoff:%Y-%m-%d %H:%M:%S}', "
            f"retain_last => {args.retain_last})"
        ).first()
        after = stats(spark)
        print(f"before:  {before}")
        print(f"rewrite: {rewritten.asDict()}")
        print(f"expire:  {expired.asDict()}")
        print(f"after:   {after}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
