"""Bronze of the full set (the ISIC archive snapshot) into the full-set warehouse, with Iceberg MERGE (idempotent).

Tables (docs/gke-design.md §3.2, data-plan.md §5), in --namespace (default lakegcs.bronze):
    isic_image_objects  one row per unpacked image object, from the unpack job's member lists
                        (spark/jobs/unpack_snapshot.py: key, bytes, CRC-32, sha256, content type)
    isic_metadata       one row per image, from ISIC_metadata.parquet: the sample's fields (pixels_x and pixels_y
                        are not in the snapshot, so NULL) plus the 17 fields only the snapshot has

The same convention columns as the sample bronze (bronze_isic.py). The snapshot has no package sha256 (S3 gives a
multipart ETag only), so source_package_sha256 is NULL and source_package_etag carries the ETag of the manifest.
The run refuses to start unless the unpack check passed (summary.json), and stops before writing if an image has
no metadata row or the other way round, or if the Parquet has a column this job does not know.

Usage (Spark image; the paths are gs:// on GKE, file:// for the local test on the sample zip):
    spark-submit bronze_full.py --unpack-state <state> --metadata <ISIC_metadata.parquet> \
        --object-root gs://<lake bucket>/raw/isic_archive [--namespace lakegcs.bronze] [--reports /reports]
    --only-unpacked-metadata keeps only the metadata rows of unpacked images: for the local test on a part of the
    archive, never for the full run.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import uuid
from datetime import UTC, datetime
from pathlib import Path

from catalog_session import catalog_session
from lake_merge import conform, record_hash, upsert
from pyspark.sql import DataFrame, SparkSession
from pyspark.sql import functions as F

DATASET = "isic_archive_snapshot"
PACKAGE_URL = "https://isic-archive.s3.amazonaws.com/snapshots/ISIC_images.zip"
PACKAGE_ETAG = "002aa8949cf53e35661ebc14f31c19aa-6800"  # manifest.full.json (HEAD before the transfer)
KEYS = ["dataset_id", "isic_id"]
ISIC_ID = r"^ISIC_[0-9]{7}$"
PROPS = "TBLPROPERTIES ('format-version' = '2', 'write.parquet.compression-codec' = 'zstd')"

# The snapshot's columns with their bronze types (data-plan.md §2.1; read from the Parquet's schema).
METADATA_TYPES = {
    "isic_id": "STRING",
    "lesion_id": "STRING",
    "patient_id": "STRING",
    "attribution": "STRING",
    "copyright_license": "STRING",
    "age_approx": "INT",
    "sex": "STRING",
    "anatom_site_1": "STRING",
    "anatom_site_2": "STRING",
    "anatom_site_3": "STRING",
    "anatom_site_4": "STRING",
    "anatom_site_5": "STRING",
    "anatom_site_special": "STRING",
    "concomitant_biopsy": "BOOLEAN",
    "melanocytic": "BOOLEAN",
    "diagnosis_1": "STRING",
    "diagnosis_2": "STRING",
    "diagnosis_3": "STRING",
    "diagnosis_4": "STRING",
    "diagnosis_5": "STRING",
    "diagnosis_confirm_type": "STRING",
    "image_type": "STRING",
    "fitzpatrick_skin_type": "STRING",
    "personal_hx_mm": "BOOLEAN",
    "family_hx_mm": "BOOLEAN",
    "acquisition_day": "INT",
    "clin_size_long_diam_mm": "DECIMAL(5,2)",
    "mel_mitotic_index": "STRING",
    "mel_thick_mm": "DECIMAL(5,2)",
    "mel_ulcer": "BOOLEAN",
    "dermoscopic_type": "STRING",
    "tbp_tile_type": "STRING",
    "image_manipulation": "STRING",
    "rcm_case_id": "STRING",
}
NOT_IN_SNAPSHOT = {"pixels_x": "INT", "pixels_y": "INT"}  # sample columns the snapshot does not have

CONVENTION_DDL = """
    event_timestamp TIMESTAMP NOT NULL COMMENT 'snapshot release instant (UTC), ingest/dataset_releases.csv',
    ingested_at TIMESTAMP NOT NULL COMMENT 'first write of this row to the lake (UTC)',
    ingest_run_id STRING NOT NULL COMMENT 'run that last wrote this row',
    source_file STRING NOT NULL COMMENT 'file the row was read from',
    source_file_sha256 STRING NOT NULL COMMENT 'sha256 of that file (member lists: of all batch files, in order)',
    source_package_sha256 STRING COMMENT 'NULL: S3 gives the snapshot a multipart ETag, no sha256',
    source_package_etag STRING NOT NULL COMMENT 'S3 ETag of the snapshot zip, from the transfer manifest',
    record_hash STRING NOT NULL COMMENT 'sha256 of the source columns and event_timestamp'
"""


def images_ddl(table: str) -> str:
    return f"""
CREATE TABLE IF NOT EXISTS {table} (
    isic_id STRING NOT NULL COMMENT 'entity key: image',
    lesion_id STRING COMMENT 'entity key: lesion',
    patient_id STRING COMMENT 'entity key: patient',
    object_uri STRING NOT NULL COMMENT 'image object in the lake bucket',
    object_key STRING NOT NULL,
    bytes BIGINT NOT NULL,
    crc32 STRING NOT NULL COMMENT 'CRC-32 of the member, checked against the zip central directory',
    sha256 STRING NOT NULL COMMENT 'sha256 of the image file',
    content_type STRING NOT NULL,
    dataset_id STRING NOT NULL COMMENT 'source package id (partition)',
    source_dataset STRING NOT NULL,
    source_package_url STRING,
    licence STRING NOT NULL COMMENT 'per image: CC-BY, CC-BY-NC or CC-0',
    licence_level STRING NOT NULL,
    attribution STRING,
    {CONVENTION_DDL}
) USING iceberg
PARTITIONED BY (dataset_id)
COMMENT 'Bronze (full set): one row per unpacked image object of the ISIC archive snapshot. Licence per row.'
{PROPS}
"""


def metadata_ddl(table: str) -> str:
    columns = {**METADATA_TYPES, **NOT_IN_SNAPSHOT}
    body = ",\n    ".join(f"{name} {kind}{' NOT NULL' if name == 'isic_id' else ''}" for name, kind in columns.items())
    return f"""
CREATE TABLE IF NOT EXISTS {table} (
    {body},
    dataset_id STRING NOT NULL COMMENT 'source package id (partition)',
    {CONVENTION_DDL}
) USING iceberg
PARTITIONED BY (dataset_id, diagnosis_1)
COMMENT 'Bronze (full set): ISIC archive snapshot metadata, one row per image. Licence per row (copyright_license).'
{PROPS}
"""


def sha256_of(spark: SparkSession, uri: str) -> str:
    """sha256 of one file or of a folder's files in name order (read on the driver; gs:// or file://)."""
    digest = hashlib.sha256()
    for _, content in sorted(spark.sparkContext.binaryFiles(uri).collect()):
        digest.update(content)
    return digest.hexdigest()


def unpack_summary(spark: SparkSession, state: str) -> dict:
    text = "".join(row.value for row in spark.read.text(f"{state}/summary.json").collect())
    return json.loads(text)


def check_metadata_columns(frame: DataFrame) -> None:
    unknown = sorted(set(frame.columns) - set(METADATA_TYPES))
    missing = sorted(set(METADATA_TYPES) - set(frame.columns))
    if unknown or missing:
        raise SystemExit(f"ISIC_metadata.parquet: unknown columns {unknown}, missing columns {missing}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--unpack-state", required=True, help="the unpack job's state folder (summary, members/)")
    parser.add_argument("--metadata", required=True, help="ISIC_metadata.parquet")
    parser.add_argument("--object-root", required=True, help="URI of the unpack output (images/ below it)")
    parser.add_argument("--object-key-prefix", default="raw/isic_archive/", help="object key = prefix + member key")
    parser.add_argument("--namespace", default="lakegcs.bronze")
    parser.add_argument("--dataset", default=DATASET)
    parser.add_argument("--ingest-dir", type=Path, default=Path("/opt/dataplatform/ingest"))
    parser.add_argument("--reports", type=Path, default=Path("/reports"))
    parser.add_argument("--only-unpacked-metadata", action="store_true", help="local test on part of the archive")
    args = parser.parse_args()
    if not re.fullmatch(r"(lake|lakegcs)\.[a-z][a-z0-9_]*", args.namespace):
        raise SystemExit(f"--namespace must look like lake.<name> or lakegcs.<name>, got {args.namespace!r}")
    images_table, metadata_table = f"{args.namespace}.isic_image_objects", f"{args.namespace}.isic_metadata"

    sys.path.insert(0, str(args.ingest_dir))
    from releases import release_for  # standard library only

    release = release_for(args.dataset)
    run_id = str(uuid.uuid4())
    run_at = datetime.now(UTC).replace(microsecond=0)
    spark = catalog_session("bronze-full", [args.namespace])
    try:
        summary = unpack_summary(spark, args.unpack_state)
        if summary.get("check") != "passed":
            print(f"the unpack check did not pass ({summary.get('check')}): nothing written", file=sys.stderr)
            return 1
        spark.sql(f"CREATE NAMESPACE IF NOT EXISTS {args.namespace}")
        spark.sql(images_ddl(images_table))
        spark.sql(metadata_ddl(metadata_table))

        members_uri = f"{args.unpack_state}/members"
        members = spark.read.schema(
            "member STRING, key STRING, kind STRING, bytes BIGINT, crc32 STRING, sha256 STRING, content_type STRING"
        ).json(f"{members_uri}/batch-*.jsonl")
        images = members.filter(F.col("kind") == "image").withColumn(
            "isic_id", F.regexp_extract("key", r"^images/([^/]+)\.[A-Za-z]+$", 1)
        )
        raw_meta = spark.read.parquet(args.metadata)
        check_metadata_columns(raw_meta)
        if args.only_unpacked_metadata:
            raw_meta = raw_meta.join(images.select("isic_id"), "isic_id", "left_semi")
        checks = {
            "member_rows": members.count(),
            "image_rows": images.count(),
            "image_ids_not_isic": images.filter(~F.col("isic_id").rlike(ISIC_ID)).count(),
            "duplicate_image_ids": images.count() - images.select("isic_id").distinct().count(),
            "metadata_rows": raw_meta.count(),
            "duplicate_metadata_ids": raw_meta.count() - raw_meta.select("isic_id").distinct().count(),
            "images_without_metadata": images.join(raw_meta, "isic_id", "left_anti").count(),
            "metadata_without_image": raw_meta.join(images, "isic_id", "left_anti").count(),
        }
        problems = [k for k in checks if k not in ("member_rows", "image_rows", "metadata_rows") and checks[k]]
        if checks["image_rows"] != summary["central_directory"]["images"]:
            problems.append("image rows differ from the images of the unpack summary")
        if problems:
            print(json.dumps({"checks": checks, "problems": problems}, indent=2), file=sys.stderr)
            return 1

        lineage = {
            "event_timestamp": F.lit(release.release_timestamp),
            "dataset_id": F.lit(args.dataset),
            "source_package_sha256": F.lit(None).cast("string"),
            "source_package_etag": F.lit(PACKAGE_ETAG),
        }

        def convention(frame: DataFrame, source_file: str, file_sha256: str) -> DataFrame:
            frame = frame.withColumns({k: lineage[k] for k in ("dataset_id", "event_timestamp")})
            hashed = [c for c in frame.columns]
            return frame.withColumns(
                {
                    "record_hash": record_hash(hashed),
                    "ingested_at": F.lit(run_at),
                    "ingest_run_id": F.lit(run_id),
                    "source_file": F.lit(source_file),
                    "source_file_sha256": F.lit(file_sha256),
                    "source_package_sha256": lineage["source_package_sha256"],
                    "source_package_etag": lineage["source_package_etag"],
                }
            )

        # The Parquet is one 8 MB file, so one partition: spread it before conform's row check, so that no single
        # task runs for minutes (the driver's watchdog counts finished tasks).
        meta = raw_meta.repartition(24, "isic_id").select(
            *[F.col(name).cast(kind.lower()).alias(name) for name, kind in METADATA_TYPES.items()],
            *[F.lit(None).cast(kind.lower()).alias(name) for name, kind in NOT_IN_SNAPSHOT.items()],
        )
        meta = convention(meta, "ISIC_metadata.parquet", sha256_of(spark, args.metadata))
        m = meta.select("isic_id", "lesion_id", "patient_id", "copyright_license", "attribution")
        objects = images.join(m, "isic_id").select(
            "isic_id",
            "lesion_id",
            "patient_id",
            F.concat(F.lit(args.object_root.rstrip("/") + "/"), F.col("key")).alias("object_uri"),
            F.concat(F.lit(args.object_key_prefix), F.col("key")).alias("object_key"),
            "bytes",
            "crc32",
            "sha256",
            "content_type",
            F.lit("ISIC Archive snapshot").alias("source_dataset"),
            F.lit(PACKAGE_URL).alias("source_package_url"),
            F.col("copyright_license").alias("licence"),
            F.lit("image").alias("licence_level"),
            "attribution",
        )
        objects = convention(objects, "unpack member lists (members/batch-*.jsonl)", sha256_of(spark, members_uri))

        results = []
        for table, frame in ((images_table, objects), (metadata_table, meta)):
            results.append(upsert(spark, table, conform(spark, frame, table), KEYS, run_id))
        report = {
            "job": "bronze-full",
            "run_id": run_id,
            "run_at": run_at.isoformat(),
            "dataset_id": args.dataset,
            "event_timestamp": release.release_timestamp.isoformat(),
            "checks": checks,
            "image_bytes": images.agg(F.sum("bytes")).first()[0],
            "by_content_type": {r.content_type: r["count"] for r in images.groupBy("content_type").count().collect()},
            "tables": results,
        }
        text = json.dumps(report, indent=2, default=str)
        print(text)
        if args.reports.is_dir():
            (args.reports / "runs").mkdir(exist_ok=True)
            (args.reports / "runs" / f"bronze-full-{run_at:%Y%m%dT%H%M%SZ}.json").write_text(text + "\n")
        return 0
    finally:
        spark.stop()


if __name__ == "__main__":
    sys.exit(main())
