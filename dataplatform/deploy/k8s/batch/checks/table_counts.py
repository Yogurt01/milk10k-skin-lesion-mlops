"""Row counts and last snapshot of the sample lake's bronze and silver tables: the output check after silver-sample
(docs/gke-design.md §4.5). Run by the job table-counts with spark-submit in the Spark image; read only."""

from __future__ import annotations

import sys

sys.path.insert(0, "/opt/dataplatform/jobs")

from lake_session import lake_session  # noqa: E402

TABLES = (
    "lake.bronze.isic_image_objects",
    "lake.bronze.isic_metadata",
    "lake.silver.isic_images",
    "lake.silver.isic_image_duplicates",
    "lake.silver.clinic_observations",
    "lake.silver.image_clinical",
)


def main() -> int:
    spark = lake_session("table-counts")
    missing = 0
    for table in TABLES:
        if not spark.catalog.tableExists(table):
            print(f"{table}: MISSING")
            missing += 1
            continue
        rows = spark.table(table).count()
        last = spark.sql(
            f"SELECT snapshot_id, committed_at FROM {table}.snapshots ORDER BY committed_at DESC LIMIT 1"
        ).first()
        print(f"{table}: {rows} rows, last snapshot {last.snapshot_id} at {last.committed_at}")
    spark.stop()
    return 1 if missing else 0


if __name__ == "__main__":
    sys.exit(main())
