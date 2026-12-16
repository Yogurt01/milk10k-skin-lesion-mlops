"""Bronze ingest of one ISIC package into lake.bronze with Spark and Iceberg MERGE (idempotent).

Tables (docs/lake-design.md, sections 4 and 5):
    lake.bronze.isic_image_objects  one row per image object, from manifest.csv; partitioned by dataset_id
    lake.bronze.isic_metadata       one row per image, from the ISIC metadata CSV; by dataset_id, diagnosis_1

Every row carries the entity keys (isic_id, lesion_id, patient_id), event_timestamp (the dataset's release instant
from ingest/dataset_releases.csv, UTC), ingested_at, ingest_run_id, source_file, source_file_sha256,
source_package_sha256 and record_hash (sha256 of the row's source columns and event_timestamp; the lineage columns
are left out, so they describe the run that last changed the row).

Idempotence: only rows whose (dataset_id, isic_id, record_hash) is not yet in the table are merged. When there are
none, nothing is written and no snapshot is created. Changed rows are updated (ingested_at kept), new rows inserted.

Usage (in the Spark job image, through `make -C dataplatform ingest`):
    spark-submit bronze_isic.py --dataset isic2018_task3_train [--source-root /source] [--ingest-dir ...]
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path

from lake_session import lake_session
from pyspark.sql import DataFrame, SparkSession
from pyspark.sql import functions as F
from pyspark.sql.types import StructType

NAMESPACE = "lake.bronze"
IMAGES = f"{NAMESPACE}.isic_image_objects"
METADATA = f"{NAMESPACE}.isic_metadata"
RAW_BUCKET = "raw"
MANIFEST_FILE = "manifest.csv"
META_JSON = "manifest.meta.json"
METADATA_FILE = "isic_metadata_collection66.csv"
KEYS = ["dataset_id", "isic_id"]
SEPARATOR = "\x1f"  # unit separator: cannot occur in the CSV values
NULL_MARK = "\x00"

TABLE_PROPERTIES = "TBLPROPERTIES ('format-version' = '2', 'write.parquet.compression-codec' = 'zstd')"

CONVENTION_DDL = """
    event_timestamp TIMESTAMP NOT NULL COMMENT 'release instant of the dataset (UTC), from ingest/dataset_releases.csv',
    ingested_at TIMESTAMP NOT NULL COMMENT 'first write of this row to the lake (UTC)',
    ingest_run_id STRING NOT NULL COMMENT 'run that last wrote this row',
    source_file STRING NOT NULL COMMENT 'file the row was read from',
    source_file_sha256 STRING NOT NULL COMMENT 'sha256 of that file',
    source_package_sha256 STRING NOT NULL COMMENT 'sha256 of the source package (zip)',
    record_hash STRING NOT NULL COMMENT 'sha256 of the source columns and event_timestamp'
"""

IMAGES_DDL = f"""
CREATE TABLE IF NOT EXISTS {IMAGES} (
    isic_id STRING NOT NULL COMMENT 'entity key: image',
    lesion_id STRING COMMENT 'entity key: lesion',
    patient_id STRING COMMENT 'entity key: patient (NULL when the source has none)',
    object_uri STRING NOT NULL COMMENT 'image object in MinIO',
    object_key STRING NOT NULL,
    bytes BIGINT NOT NULL,
    sha256 STRING NOT NULL COMMENT 'sha256 of the image file',
    content_type STRING NOT NULL,
    dataset_id STRING NOT NULL COMMENT 'source package id (partition)',
    source_dataset STRING NOT NULL,
    source_package_url STRING,
    licence STRING NOT NULL,
    licence_level STRING NOT NULL,
    attribution STRING,
    {CONVENTION_DDL}
) USING iceberg
PARTITIONED BY (dataset_id)
COMMENT 'Bronze: one row per raw image object (from the package manifest). Licence CC-BY-NC, non-commercial use.'
{TABLE_PROPERTIES}
"""

METADATA_DDL = f"""
CREATE TABLE IF NOT EXISTS {METADATA} (
    isic_id STRING NOT NULL COMMENT 'entity key: image',
    lesion_id STRING COMMENT 'entity key: lesion',
    patient_id STRING COMMENT 'entity key: patient (NULL when the source has none)',
    attribution STRING,
    copyright_license STRING,
    age_approx INT,
    sex STRING,
    anatom_site_1 STRING,
    anatom_site_2 STRING,
    anatom_site_3 STRING,
    anatom_site_special STRING,
    concomitant_biopsy BOOLEAN,
    melanocytic BOOLEAN,
    diagnosis_1 STRING COMMENT 'Benign / Malignant / Indeterminate (partition)',
    diagnosis_2 STRING,
    diagnosis_3 STRING,
    diagnosis_confirm_type STRING,
    image_type STRING,
    pixels_x INT,
    pixels_y INT,
    dataset_id STRING NOT NULL COMMENT 'source package id (partition)',
    {CONVENTION_DDL}
) USING iceberg
PARTITIONED BY (dataset_id, diagnosis_1)
COMMENT 'Bronze: ISIC Archive metadata, one row per image. Licence CC-BY-NC, non-commercial use.'
{TABLE_PROPERTIES}
"""

INT_COLUMNS = ["age_approx", "pixels_x", "pixels_y"]
BOOL_COLUMNS = ["concomitant_biopsy", "melanocytic"]


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def read_csv_as_strings(spark: SparkSession, path: Path) -> DataFrame:
    """Read a CSV with a header; every column a string, empty strings as NULL."""
    header = path.open(encoding="utf-8").readline().strip().split(",")
    schema = StructType.fromJson({"type": "struct", "fields": [_string_field(c) for c in header]})
    frame = (
        spark.read.option("header", True)
        .option("quote", '"')
        .option("escape", '"')
        .option("mode", "FAILFAST")
        .schema(schema)
        .csv(f"file://{path}")
    )
    return frame.select([F.when(F.trim(F.col(c)) == "", None).otherwise(F.col(c)).alias(c) for c in header])


def _string_field(name: str) -> dict:
    return {"name": name, "type": "string", "nullable": True, "metadata": {}}


def record_hash(columns: list[str]):
    parts = [F.coalesce(F.col(c).cast("string"), F.lit(NULL_MARK)) for c in columns]
    return F.sha2(F.concat_ws(SEPARATOR, *parts), 256)


def with_target_schema(spark: SparkSession, frame: DataFrame, table: str) -> DataFrame:
    """Re-create the frame with the table's column order and nullability; a NULL in a required column fails here."""
    schema = spark.table(table).schema
    ordered = frame.select([F.col(field.name).cast(field.dataType) for field in schema])
    return spark.createDataFrame(ordered.rdd, schema, verifySchema=True)


def check_unique_keys(frame: DataFrame, name: str) -> None:
    rows = frame.count()
    distinct = frame.select(*KEYS).distinct().count()
    if rows != distinct:
        raise SystemExit(f"{name}: {rows - distinct} duplicate (dataset_id, isic_id) keys in the source")


def snapshot_ids(spark: SparkSession, table: str) -> list[int]:
    rows = spark.sql(f"SELECT snapshot_id FROM {table}.snapshots ORDER BY committed_at").collect()
    return [row.snapshot_id for row in rows]


def upsert(spark: SparkSession, table: str, source: DataFrame, run_id: str) -> dict:
    """Merge the rows that are new or changed; write nothing when there are none."""
    before = snapshot_ids(spark, table)
    target = spark.table(table).select(*KEYS, "record_hash")
    # localCheckpoint cuts the lineage to the target table: Spark 4.1 cannot plan a MERGE whose source still
    # references the target ("No plan for TableReference"), and the delta must not change while it is merged.
    delta = source.join(target, on=[*KEYS, "record_hash"], how="left_anti").localCheckpoint(eager=True)
    changed = delta.join(target.select(*KEYS), on=KEYS, how="left_semi").count()
    total_delta = delta.count()
    inserted = total_delta - changed
    if total_delta:
        view = f"bronze_delta_{run_id.replace('-', '')}"
        delta.createOrReplaceTempView(view)
        assignments = ", ".join(f"t.{c} = s.{c}" for c in source.columns if c != "ingested_at")
        spark.sql(
            f"MERGE INTO {table} t USING {view} s "
            "ON t.dataset_id = s.dataset_id AND t.isic_id = s.isic_id "
            f"WHEN MATCHED THEN UPDATE SET {assignments} "
            "WHEN NOT MATCHED THEN INSERT *"
        )
    after = snapshot_ids(spark, table)
    return {
        "table": table,
        "source_rows": source.count(),
        "inserted": inserted,
        "updated": changed,
        "unchanged": source.count() - total_delta,
        "merge": "written" if total_delta else "skipped (no new or changed rows)",
        "table_rows": spark.table(table).count(),
        "snapshots_before": len(before),
        "snapshots_after": len(after),
        "current_snapshot_before": before[-1] if before else None,
        "current_snapshot_after": after[-1] if after else None,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--dataset", required=True, help="dataset_id = folder name under the source root")
    parser.add_argument("--source-root", type=Path, default=Path("/source"))
    parser.add_argument("--ingest-dir", type=Path, default=Path("/opt/dataplatform/ingest"))
    args = parser.parse_args()

    sys.path.insert(0, str(args.ingest_dir))
    from releases import release_for  # standard library only; dataset_releases.csv sits next to it

    release = release_for(args.dataset)
    package = args.source_root / args.dataset
    meta = json.loads((package / META_JSON).read_text(encoding="utf-8"))
    if meta["source_dataset"] != release.source_dataset:
        raise SystemExit(f"{META_JSON} names {meta['source_dataset']!r}, the release file {release.source_dataset!r}")

    run_id = str(uuid.uuid4())
    run_at = datetime.now(timezone.utc).replace(microsecond=0)  # noqa: UP017 (the job image runs Python 3.10)
    spark = lake_session("bronze-isic")
    try:
        spark.sql(f"CREATE NAMESPACE IF NOT EXISTS {NAMESPACE}")
        spark.sql(IMAGES_DDL)
        spark.sql(METADATA_DDL)

        def convention(frame: DataFrame, source_file: str, hashed: list[str]) -> DataFrame:
            frame = frame.withColumn("dataset_id", F.lit(args.dataset)).withColumn(
                "event_timestamp", F.lit(release.release_timestamp)
            )
            return (
                frame.withColumn("record_hash", record_hash(hashed))
                .withColumn("ingested_at", F.lit(run_at))
                .withColumn("ingest_run_id", F.lit(run_id))
                .withColumn("source_file", F.lit(source_file))
                .withColumn("source_file_sha256", F.lit(sha256_file(package / source_file)))
                .withColumn("source_package_sha256", F.lit(meta["package_sha256"]))
            )

        # image objects, from the manifest
        manifest = read_csv_as_strings(spark, package / MANIFEST_FILE)
        wrong = manifest.filter(F.col("source_dataset") != release.source_dataset).count()
        if wrong:
            raise SystemExit(f"{wrong} manifest rows name another source_dataset than {release.source_dataset!r}")
        images = manifest.select(
            "isic_id",
            "lesion_id",
            "patient_id",
            F.concat(F.lit(f"s3://{RAW_BUCKET}/"), F.col("object_key")).alias("object_uri"),
            "object_key",
            F.col("bytes").cast("bigint").alias("bytes"),
            "sha256",
            F.lit("image/jpeg").alias("content_type"),
            "source_dataset",
            "source_package_url",
            "licence",
            "licence_level",
            "attribution",
        )
        images = convention(images, MANIFEST_FILE, [*images.columns, "dataset_id", "event_timestamp"])
        images = with_target_schema(spark, images, IMAGES)

        # metadata, from the ISIC metadata CSV (typed; a value that does not convert stops the job)
        raw_meta = read_csv_as_strings(spark, package / METADATA_FILE)
        for column in INT_COLUMNS:
            bad = raw_meta.filter(F.col(column).isNotNull() & F.col(column).cast("int").isNull()).count()
            if bad:
                raise SystemExit(f"{METADATA_FILE}: {bad} values of {column} are not integers")
        for column in BOOL_COLUMNS:
            bad = raw_meta.filter(F.col(column).isNotNull() & ~F.col(column).isin("True", "False")).count()
            if bad:
                raise SystemExit(f"{METADATA_FILE}: {bad} values of {column} are not True/False")
        if "patient_id" not in raw_meta.columns:
            raw_meta = raw_meta.withColumn("patient_id", F.lit(None).cast("string"))
        metadata = raw_meta.select(
            *[
                F.col(c).cast("int").alias(c)
                if c in INT_COLUMNS
                else (F.col(c) == F.lit("True")).alias(c)
                if c in BOOL_COLUMNS
                else F.col(c)
                for c in raw_meta.columns
            ]
        )
        metadata = convention(metadata, METADATA_FILE, [*metadata.columns, "dataset_id", "event_timestamp"])
        metadata = with_target_schema(spark, metadata, METADATA)

        results = []
        for table, frame in ((IMAGES, images), (METADATA, metadata)):
            check_unique_keys(frame, table)
            results.append(upsert(spark, table, frame, run_id))

        manifest_rows = manifest.count()
        summary = {
            "run_id": run_id,
            "dataset_id": args.dataset,
            "event_timestamp": release.release_timestamp.isoformat(),
            "manifest_rows": manifest_rows,
            "tables": results,
        }
        print(json.dumps(summary, indent=2, default=str))
        dataset_rows = [spark.table(t).filter(F.col("dataset_id") == args.dataset).count() for t in (IMAGES, METADATA)]
        if any(rows != manifest_rows for rows in dataset_rows):
            print(f"bronze rows {dataset_rows} differ from the manifest ({manifest_rows})", file=sys.stderr)
            return 1
        return 0
    finally:
        spark.stop()


if __name__ == "__main__":
    sys.exit(main())
