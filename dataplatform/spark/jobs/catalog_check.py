"""Check that Spark and Trino share one Iceberg catalog: each engine lists and reads the other's table.

Run through `make -C dataplatform catalog-check`, which calls this job twice around a Trino step:

    create   Spark creates namespace lake.smoke and table lake.smoke.created_by_spark (one row)
    (Trino lists lake.smoke, reads created_by_spark, creates created_by_trino: trino/checks/catalog_check.sql)
    list     Spark lists lake.smoke and reads created_by_trino; fails if either table is missing

Re-runnable: tables are replaced, not appended to.
"""

from __future__ import annotations

import argparse
import sys

from lake_session import lake_session

NAMESPACE = "lake.smoke"
EXPECTED = {"created_by_spark", "created_by_trino"}


def create(spark) -> None:
    spark.sql(f"CREATE NAMESPACE IF NOT EXISTS {NAMESPACE}")
    spark.sql(
        f"CREATE OR REPLACE TABLE {NAMESPACE}.created_by_spark "
        "(id INT, engine STRING, created_at TIMESTAMP) USING iceberg"
    )
    spark.sql(f"INSERT INTO {NAMESPACE}.created_by_spark VALUES (1, 'spark', current_timestamp())")
    print(f"spark: created {NAMESPACE}.created_by_spark")
    spark.sql(f"SHOW TABLES IN {NAMESPACE}").show(truncate=False)


def list_tables(spark) -> int:
    tables = spark.sql(f"SHOW TABLES IN {NAMESPACE}")
    tables.show(truncate=False)
    names = {row.tableName for row in tables.collect()}
    missing = EXPECTED - names
    if missing:
        print(f"spark: missing tables in {NAMESPACE}: {sorted(missing)}", file=sys.stderr)
        return 1
    print(f"spark: reading {NAMESPACE}.created_by_trino")
    spark.sql(f"SELECT * FROM {NAMESPACE}.created_by_trino").show(truncate=False)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("step", choices=["create", "list"])
    args = parser.parse_args()
    spark = lake_session(f"catalog-check-{args.step}")
    try:
        if args.step == "create":
            create(spark)
            return 0
        return list_tables(spark)
    finally:
        spark.stop()


if __name__ == "__main__":
    sys.exit(main())
