"""Copy the silver tables into the throw-away namespace lake.gx_faults with fixed, documented corruptions.

Real silver is never touched. Corruptions, on isic_images only (rows chosen by isic_id order, so every run is
the same):
    rows 0-4    isic_id replaced by the isic_id of rows 5-9       -> 5 duplicated isic_id (10 rows involved)
    rows 10-19  diagnosis_ham7 set to NULL                         -> 10 NULL labels
    rows 20-22  age_approx set to 150                              -> 3 ages out of range
    rows 23-24  sha256 set to 'not-a-sha256-<n>'                   -> 2 malformed hashes
    row  25     licence set to 'CC-BY-SA'                          -> 1 unknown licence
The other silver tables are copied unchanged.

Usage (job image): spark-submit inject_faults.py create | drop
"""

from __future__ import annotations

import sys

sys.path.insert(0, "/opt/dataplatform/jobs")

NAMESPACE = "lake.gx_faults"
TABLES = ("isic_images", "isic_image_duplicates", "clinic_observations", "image_clinical", "image_stats")


def corrupt(frame):
    from pyspark.sql import Window
    from pyspark.sql import functions as F

    n = F.row_number().over(Window.orderBy("isic_id")) - 1
    numbered = frame.withColumn("_n", n)
    ids = numbered.filter("_n BETWEEN 5 AND 9").select((F.col("_n") - 5).alias("_n"), F.col("isic_id").alias("_dup"))
    return (
        numbered.join(F.broadcast(ids), "_n", "left")
        .withColumn("isic_id", F.coalesce("_dup", "isic_id"))
        .withColumn("diagnosis_ham7", F.when(F.col("_n").between(10, 19), None).otherwise(F.col("diagnosis_ham7")))
        .withColumn("age_approx", F.when(F.col("_n").between(20, 22), 150).otherwise(F.col("age_approx")))
        .withColumn(
            "sha256",
            F.when(F.col("_n").between(23, 24), F.concat(F.lit("not-a-sha256-"), F.col("_n"))).otherwise(
                F.col("sha256")
            ),
        )
        .withColumn("licence", F.when(F.col("_n") == 25, "CC-BY-SA").otherwise(F.col("licence")))
        .select(*frame.columns)
    )


def main() -> int:
    from lake_session import lake_session

    action = sys.argv[1] if len(sys.argv) > 1 else ""
    if action not in ("create", "drop"):
        print(__doc__)
        return 2
    spark = lake_session(f"gx-faults-{action}")
    try:
        if action == "create":
            spark.sql(f"CREATE NAMESPACE IF NOT EXISTS {NAMESPACE}")
            for table in TABLES:
                frame = spark.table(f"lake.silver.{table}")
                if table == "isic_images":
                    frame = corrupt(frame)
                frame.writeTo(f"{NAMESPACE}.{table}").using("iceberg").createOrReplace()
                print(f"{NAMESPACE}.{table}: {spark.table(f'{NAMESPACE}.{table}').count()} rows")
        else:
            for table in TABLES:
                spark.sql(f"DROP TABLE IF EXISTS {NAMESPACE}.{table} PURGE")
            spark.sql(f"DROP NAMESPACE IF EXISTS {NAMESPACE}")
            print(f"{NAMESPACE} dropped")
        return 0
    finally:
        spark.stop()


if __name__ == "__main__":
    sys.exit(main())
