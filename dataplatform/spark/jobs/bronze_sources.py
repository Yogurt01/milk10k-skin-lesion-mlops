"""Bronze of every runnable source into <namespace>.source_images (shared schema), with Iceberg MERGE (idempotent).

One adapter per registry row with status `use` (reference/sources.csv, spark/jobs/sources/): the ISIC collections
(ham10000, milk10k, bcn20000, pad_ufes_20, isic2024) from their image lists, and isic_other for every snapshot image
in no list. One row per image per source: an image in two collections has two rows; silver resolves that.

Checks before the write (exit 1, nothing written):
    - the snapshot metadata has one row per isic_id;
    - the distinct isic_ids over all sources equal the snapshot's rows (581,002 for the full snapshot), so the
      per-source counts add up to the snapshot once each image is counted once;
    - every list row is an ISIC id.
Counted and reported, not hidden: list rows missing from the snapshot, the difference to the published count of
each source, and rows whose list attribution or licence differs from the snapshot's. The report goes to
<reports>/sources/bronze-counts.json (the data cards read it) and <reports>/runs/.

Usage (job image; local paths are under /source, the read-only DP_DATA_DIR; gs:// on GKE):
    spark-submit bronze_sources.py --metadata /source/isic_archive_snapshot/ISIC_metadata.parquet \
        --lists /source/isic_collections [--objects lake.bronze.isic_image_objects] [--namespace lake.bronze]
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import uuid
from datetime import UTC, datetime
from pathlib import Path

from bronze_full import sha256_of
from catalog_session import catalog_session
from lake_merge import conform, record_hash, upsert
from pyspark import StorageLevel
from pyspark.sql import DataFrame, SparkSession
from pyspark.sql import functions as F
from sources import registry
from sources.isic import ISIC_ID, adapters, original_metadata

SNAPSHOT_DATASET = "isic_archive_snapshot"  # its release instant is the event time of every row (dataset_releases)
KEYS = ["dataset", "source_id"]
PROPS = "TBLPROPERTIES ('format-version' = '2', 'write.parquet.compression-codec' = 'zstd')"
CONTENT = [
    "dataset",
    "source_id",
    "image_key",
    "isic_id",
    "lesion_id",
    "patient_id",
    "licence",
    "licence_level",
    "attribution",
    "modality",
    "image_type_original",
    "diagnosis_original",
    "list_attribution",
    "list_licence",
    "collection_ids",
    "original_metadata",
    "object_uri",
    "sha256",
    "bytes",
    "adapter",
    "adapter_version",
]


def ddl(table: str) -> str:
    return f"""CREATE TABLE IF NOT EXISTS {table} (
    dataset STRING NOT NULL COMMENT 'source name from reference/sources.csv',
    source_id STRING NOT NULL COMMENT 'image id inside the source (isic_id for ISIC sources)',
    image_key STRING NOT NULL COMMENT '<dataset>:<source_id>, the Feast join key across sources',
    isic_id STRING, lesion_id STRING, patient_id STRING,
    licence STRING NOT NULL COMMENT 'licence of this image (CC-0, CC-BY, CC-BY-NC) or of the dataset',
    licence_level STRING NOT NULL COMMENT 'image or dataset: where the licence comes from',
    attribution STRING NOT NULL,
    modality STRING NOT NULL COMMENT 'dermoscopic, clinical, tbp_tile, rcm or unknown',
    image_type_original STRING,
    diagnosis_original STRING NOT NULL COMMENT 'diagnosis_1|diagnosis_2|diagnosis_3 as the source gives it, unmapped',
    list_attribution STRING COMMENT 'attribution in the collection list (API), when it was read',
    list_licence STRING COMMENT 'licence in the collection list (API)',
    collection_ids ARRAY<INT> COMMENT 'the ISIC collections of this source that list the image',
    original_metadata MAP<STRING, STRING> COMMENT 'every source column as text, untouched',
    object_uri STRING, sha256 STRING, bytes BIGINT COMMENT 'image object, when the lake holds it',
    adapter STRING NOT NULL, adapter_version STRING NOT NULL,
    event_timestamp TIMESTAMP NOT NULL, ingested_at TIMESTAMP NOT NULL, ingest_run_id STRING NOT NULL,
    source_file STRING NOT NULL, source_file_sha256 STRING NOT NULL, metadata_sha256 STRING NOT NULL,
    record_hash STRING NOT NULL
) USING iceberg PARTITIONED BY (dataset)
COMMENT 'Bronze: one row per image per source, the shared multi-source schema. Licence per row; ISIC: per image.'
{PROPS}"""


def read_objects(spark: SparkSession, table: str | None) -> DataFrame | None:
    if not table or not spark.catalog.tableExists(table):
        return None
    return spark.table(table).select("isic_id", "object_uri", "sha256", "bytes").dropDuplicates(["isic_id"])


def build(spark, sources, metadata_uri, lists_uri, objects_table):
    """All bronze rows plus the per-source check numbers (no write)."""
    raw = spark.read.parquet(metadata_uri)
    # Only the raw columns are cached (about 10 MB of Parquet); the text map of every column is built per bronze
    # row when it is written, so the 581,002-row full set fits the 1-2 GiB local driver.
    snapshot = raw.repartition(48, "isic_id").persist(StorageLevel.MEMORY_AND_DISK)
    snapshot_rows = snapshot.count()
    snapshot_ids = snapshot.select("isic_id")
    with_original = snapshot.withColumn("_original", original_metadata(raw))
    objects = read_objects(spark, objects_table)
    frames, members_by, taken = [], {}, None
    for adapter in adapters(sources):
        members = adapter.members(spark, lists_uri, snapshot_ids, taken).localCheckpoint(eager=True)
        members_by[adapter.dataset] = members
        if not adapter.rest:
            ids = members.select("isic_id")
            taken = ids if taken is None else taken.unionByName(ids).distinct().localCheckpoint(eager=True)
        frames.append(adapter.to_bronze(members, with_original, objects))
    rows = frames[0]
    for frame in frames[1:]:
        rows = rows.unionByName(frame)
    narrow = rows.select("dataset", "isic_id", "attribution", "list_attribution", "licence", "list_licence",
                         "object_uri").localCheckpoint(eager=True)  # fmt: skip
    per = {
        r.dataset: r
        for r in narrow.groupBy("dataset")
        .agg(
            F.count("*").alias("rows"),
            F.sum(
                F.when(
                    F.col("list_attribution").isNotNull() & (F.col("list_attribution") != F.col("attribution")), 1
                ).otherwise(0)
            ).alias("attribution_differs"),
            F.sum(
                F.when(F.col("list_licence").isNotNull() & (F.col("list_licence") != F.col("licence")), 1).otherwise(0)
            ).alias("licence_differs"),
            F.sum(F.when(F.col("object_uri").isNotNull(), 1).otherwise(0)).alias("with_object"),
        )
        .collect()
    }
    checks = {
        "snapshot_rows": snapshot_rows,
        "snapshot_duplicate_ids": snapshot_rows - snapshot_ids.distinct().count(),
        "distinct_isic_ids": narrow.select("isic_id").distinct().count(),
        "bronze_rows": narrow.count(),
        "sources": {},
    }
    for s in sources:
        members = members_by[s.dataset]
        list_rows = members.count()
        row = per.get(s.dataset)
        got = row.rows if row else 0
        entry = {
            "list_rows": None if s.kind == "isic_rest" else list_rows,
            "list_ids_not_isic": members.filter(~F.col("isic_id").rlike(ISIC_ID)).count(),
            "rows": got,
            "list_rows_not_in_snapshot": None if s.kind == "isic_rest" else list_rows - got,
            "published_images": s.published_images,
            "published_source": s.published_source,
            "rows_minus_published": None if s.published_images is None else got - s.published_images,
            "attribution_differs_from_list": row.attribution_differs if row else 0,
            "licence_differs_from_list": row.licence_differs if row else 0,
            "with_image_object": row.with_object if row else 0,
        }
        checks["sources"][s.dataset] = entry
    return rows, checks


def problems(checks: dict) -> list[str]:
    found = []
    if checks["snapshot_duplicate_ids"]:
        found.append("the snapshot metadata repeats an isic_id")
    if checks["distinct_isic_ids"] != checks["snapshot_rows"]:
        found.append(f"distinct isic_ids {checks['distinct_isic_ids']} != snapshot rows {checks['snapshot_rows']}")
    for name, entry in checks["sources"].items():
        if entry["list_ids_not_isic"]:
            found.append(f"{name}: list rows that are not ISIC ids")
    return found


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--metadata", required=True, help="ISIC_metadata.parquet")
    parser.add_argument("--lists", required=True, help="folder of collection_<id>.csv")
    parser.add_argument("--objects", default="lake.bronze.isic_image_objects", help="image-object table ('' = none)")
    parser.add_argument("--namespace", default="lake.bronze")
    parser.add_argument("--ingest-dir", type=Path, default=Path("/opt/dataplatform/ingest"))
    parser.add_argument("--reports", type=Path, default=Path("/reports"))
    args = parser.parse_args()
    if not re.fullmatch(r"(lake|lakegcs)\.[a-z][a-z0-9_]*", args.namespace):
        raise SystemExit(f"--namespace must look like lake.<name> or lakegcs.<name>, got {args.namespace!r}")
    table = f"{args.namespace}.source_images"
    sources = registry.runnable(registry.load())

    sys.path.insert(0, str(args.ingest_dir))
    from releases import release_for

    release = release_for(SNAPSHOT_DATASET)
    run_id, run_at = str(uuid.uuid4()), datetime.now(UTC).replace(microsecond=0)
    spark = catalog_session("bronze-sources", [args.namespace] + ([args.objects] if args.objects else []))
    try:
        rows, checks = build(spark, sources, args.metadata, args.lists, args.objects or None)
        found = problems(checks)
        if found:
            print(json.dumps({"checks": checks, "problems": found}, indent=2), file=sys.stderr)
            return 1
        metadata_sha = sha256_of(spark, args.metadata)
        list_sha = {}
        for s in sources:
            files = [f"{args.lists.rstrip('/')}/collection_{c}.csv" for c in s.collection_ids]
            list_sha[s.dataset] = (
                ("; ".join(Path(f).name for f in files), "; ".join(sha256_of(spark, f) for f in files))
                if files
                else ("ISIC_metadata.parquet", metadata_sha)
            )
        files = F.create_map(*[x for d, (n, _) in list_sha.items() for x in (F.lit(d), F.lit(n))])
        shas = F.create_map(*[x for d, (_, h) in list_sha.items() for x in (F.lit(d), F.lit(h))])
        out = (
            rows.select(*CONTENT)
            .withColumns(
                {
                    "event_timestamp": F.lit(release.release_timestamp),
                    "ingested_at": F.lit(run_at),
                    "ingest_run_id": F.lit(run_id),
                    "source_file": files[F.col("dataset")],
                    "source_file_sha256": shas[F.col("dataset")],
                    "metadata_sha256": F.lit(metadata_sha),
                }
            )
            .withColumn("record_hash", record_hash([*CONTENT, "event_timestamp", "source_file_sha256"]))
        )
        spark.sql(f"CREATE NAMESPACE IF NOT EXISTS {args.namespace}")
        spark.sql(ddl(table))
        result = upsert(spark, table, conform(spark, out, table), KEYS, run_id, delete_missing=True)
        report = {
            "job": "bronze-sources",
            "run_id": run_id,
            "run_at": run_at.isoformat(),
            "event_timestamp": release.release_timestamp.isoformat(),
            "checks": checks,
            "table": result,
        }
        text = json.dumps(report, indent=2, default=str)
        print(text)
        if args.reports.is_dir():
            for sub, name in (
                ("runs", f"bronze-sources-{run_at:%Y%m%dT%H%M%SZ}.json"),
                ("sources", "bronze-counts.json"),
            ):
                (args.reports / sub).mkdir(exist_ok=True)
                (args.reports / sub / name).write_text(text + "\n")
        return 0
    finally:
        spark.stop()


if __name__ == "__main__":
    sys.exit(main())
