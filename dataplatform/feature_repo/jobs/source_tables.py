"""Create the multi-source gold tables empty when they are missing (make feast-apply runs it before the apply).

`feast apply` reads the table of every Spark source to validate it, so the views of source_views.py need their
tables to exist; gold_sources.py fills them (docs/multi-source.md). The DDL is shared with that job
(spark/jobs/source_gold_ddl.py). Nothing is written when the tables exist.
"""

from __future__ import annotations

import sys

import _repo  # noqa: F401
from lake_session import lake_session
from source_gold_ddl import COLUMNS, ddl

NAMESPACE = "lake.gold"


def main() -> int:
    spark = lake_session("source-tables")
    try:
        spark.sql(f"CREATE NAMESPACE IF NOT EXISTS {NAMESPACE}")
        for name in COLUMNS:
            existed = spark.catalog.tableExists(f"{NAMESPACE}.{name}")
            spark.sql(ddl(NAMESPACE, name))
            print(f"{NAMESPACE}.{name}: {'exists' if existed else 'created empty'}")
        return 0
    finally:
        spark.stop()


if __name__ == "__main__":
    sys.exit(main())
