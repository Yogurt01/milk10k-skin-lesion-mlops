"""Dedup across sources into <namespace>.source_duplicates, with a report per source pair and level
(docs/multi-source-design.md, section 6).

Levels:
    isic_id  the same ISIC image listed by two sources (bronze.source_images; metadata only)
    sha256   two different images with the same file bytes (silver.source_image_hashes)
    dhash    two different images whose 64-bit dHash differ in at most --max-distance bits. Candidates are blocked:
             the hash is split into --bands bands, and only images sharing a band and a modality are compared,
             so no full cross product. With bands = max-distance + 1 every pair within the distance shares a band
             (pigeonhole), so the blocking loses no pair; a band value shared by more than --max-bucket images is
             skipped and counted (blank or uniform images), not compared. Defaults: 4 bands of 16 bits, distance
             3. A 9x8 dHash collides on dermoscopic images (the sample has 44 pairs of different lesions at
             distance 0, 51,112 at distance 7), so this level lists candidates to review, never drops an image.

Checks in the report: the two known duplicates of the sample (silver.isic_image_duplicates) are found, and for the
lesions that MILK10k shares with HAM10000 the smallest dHash distance between their images is counted per bucket.

Usage (job image): spark-submit source_dedup.py [--namespace lake.silver] [--bronze lake.bronze.source_images]
    [--bands 4 --max-distance 3]
"""

from __future__ import annotations

import argparse
import json
import sys
import uuid
from datetime import UTC, datetime
from pathlib import Path

KEYS = ["level", "image_key_a", "image_key_b"]


def halves(col):
    """Spark: the two 32-bit halves of a 16-hex-digit hash as longs (no 64-bit overflow)."""
    from pyspark.sql import functions as F

    return [F.conv(F.substring(col, start, 8), 16, 10).cast("long") for start in (1, 9)]


def hamming(a, b):
    """Spark: bits that differ between two 16-hex-digit hashes."""
    from pyspark.sql import functions as F

    (a1, a2), (b1, b2) = halves(a), halves(b)
    return F.bit_count(a1.bitwiseXOR(b1)) + F.bit_count(a2.bitwiseXOR(b2))


def find(images, stats, bronze, bands: int = 4, max_distance: int = 3, max_bucket: int = 2000):
    """Duplicate pairs at the three levels, and the blocking counts. images: silver source_images; stats: one or
    more rows per isic_id with sha256 and dhash; bronze: (dataset, isic_id, image_key) of every listing source."""
    from pyspark.sql import functions as F

    images = images.select("isic_id", "image_key", "primary_dataset", "modality", "lesion_id")
    stats = stats.select("isic_id", "image_origin", "sha256", "dhash")
    # level isic_id: the primary row against every other source that lists the image
    level1 = (
        images.select("isic_id", F.col("image_key").alias("image_key_a"), "primary_dataset")
        .join(bronze.select("isic_id", "dataset", F.col("image_key").alias("image_key_b")), "isic_id")
        .filter(F.col("dataset") != F.col("primary_dataset"))
        .select(
            F.lit("isic_id").alias("level"),
            "image_key_a",
            "image_key_b",
            F.col("isic_id").alias("isic_id_a"),
            F.col("isic_id").alias("isic_id_b"),
            F.col("primary_dataset").alias("dataset_a"),
            F.col("dataset").alias("dataset_b"),
            F.lit(None).cast("int").alias("distance"),
        )
    )

    s = stats.join(images, "isic_id")
    a = s.select(*[F.col(c).alias(c + "_a") for c in s.columns])
    b = s.select(*[F.col(c).alias(c + "_b") for c in s.columns])
    level2 = a.join(b, (F.col("sha256_a") == F.col("sha256_b")) & (F.col("isic_id_a") < F.col("isic_id_b"))).select(
        F.lit("sha256").alias("level"),
        "image_key_a",
        "image_key_b",
        "isic_id_a",
        "isic_id_b",
        F.col("primary_dataset_a").alias("dataset_a"),
        F.col("primary_dataset_b").alias("dataset_b"),
        F.lit(0).alias("distance"),
    )

    width = 16 // bands
    banded = s.select(
        "isic_id",
        "modality",
        "dhash",
        F.posexplode(F.array(*[F.substring("dhash", 1 + i * width, width) for i in range(bands)])).alias(
            "band", "value"
        ),
    )
    sizes = banded.groupBy("modality", "band", "value").count().localCheckpoint(eager=True)
    skipped = sizes.filter(F.col("count") > max_bucket)
    skipped_info = {"buckets": skipped.count(), "images": skipped.agg(F.sum("count")).first()[0] or 0}
    kept_sizes = sizes.filter(F.col("count") <= max_bucket)
    # Comparisons the join makes: n(n-1)/2 per kept bucket (a pair that shares k bands is compared k times).
    blocking = kept_sizes.agg(
        F.sum(F.col("count") * (F.col("count") - 1) / 2).cast("long").alias("comparisons"),
        F.max("count").alias("largest"),
    ).first()
    h1, h2 = halves(F.col("dhash"))
    kept = banded.join(skipped.select("modality", "band", "value"), ["modality", "band", "value"], "left_anti").select(
        "isic_id", "modality", "band", "value", h1.alias("h1"), h2.alias("h2")
    )
    x = kept.select(*[F.col(c).alias(c + "_a") for c in kept.columns])
    y = kept.select(*[F.col(c).alias(c + "_b") for c in kept.columns])
    # The distance is filtered inside the join, so only close pairs are kept: the comparisons grow with the square
    # of the images that share a band, the close pairs far less.
    close = (
        x.join(
            y,
            (F.col("modality_a") == F.col("modality_b"))
            & (F.col("band_a") == F.col("band_b"))
            & (F.col("value_a") == F.col("value_b"))
            & (F.col("isic_id_a") < F.col("isic_id_b")),
        )
        .withColumn(
            "distance",
            F.bit_count(F.col("h1_a").bitwiseXOR(F.col("h1_b"))) + F.bit_count(F.col("h2_a").bitwiseXOR(F.col("h2_b"))),
        )
        .filter(F.col("distance") <= max_distance)
        .select("isic_id_a", "isic_id_b", "distance")
        .distinct()
        .localCheckpoint(eager=True)
    )
    ia = images.select(*[F.col(c).alias(c + "_a") for c in ("isic_id", "image_key", "primary_dataset")])
    ib = images.select(*[F.col(c).alias(c + "_b") for c in ("isic_id", "image_key", "primary_dataset")])
    level3 = (
        close.join(ia, "isic_id_a")
        .join(ib, "isic_id_b")
        .select(
            F.lit("dhash").alias("level"),
            "image_key_a",
            "image_key_b",
            "isic_id_a",
            "isic_id_b",
            F.col("primary_dataset_a").alias("dataset_a"),
            F.col("primary_dataset_b").alias("dataset_b"),
            "distance",
        )
    )
    pairs = level1.unionByName(level2).unionByName(level3)
    info = {
        "band_comparisons": blocking.comparisons or 0,
        "largest_bucket": blocking.largest,
        "close_pairs": close.count(),
        "skipped_buckets": skipped_info,
    }
    return pairs, s, info


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--namespace", default="lake.silver")
    parser.add_argument("--bronze", default="lake.bronze.source_images")
    parser.add_argument("--hashes", default="", help="sha256 and dHash table (default <namespace>.source_image_hashes)")
    parser.add_argument("--bands", type=int, default=4)
    parser.add_argument("--max-distance", type=int, default=3)
    parser.add_argument("--max-bucket", type=int, default=2000)
    parser.add_argument("--reports", type=Path, default=Path("/reports"))
    args = parser.parse_args()
    if args.max_distance >= args.bands:
        raise SystemExit("--max-distance must be below --bands, or the blocking can miss pairs")
    if 16 % args.bands:
        raise SystemExit("--bands must divide the 16 hex digits of the hash")

    from catalog_session import catalog_session
    from lake_merge import conform, lineage, record_hash, upsert
    from pyspark.sql import functions as F

    ns = args.namespace
    table = f"{ns}.source_duplicates"
    run_id, run_at = str(uuid.uuid4()), datetime.now(UTC).replace(microsecond=0)
    spark = catalog_session("source-dedup", [ns, args.bronze])
    try:
        images = spark.table(f"{ns}.source_images").select(
            "isic_id", "image_key", "primary_dataset", "modality", "lesion_id", "event_timestamp"
        )
        hashes = args.hashes or f"{ns}.source_image_hashes"
        stats = spark.table(hashes).select("isic_id", "image_origin", "sha256", "dhash")
        event = images.select(F.max("event_timestamp")).first()[0]

        bronze = spark.table(args.bronze).select("dataset", "isic_id", "image_key")
        pairs, s, info = find(images, stats, bronze, args.bands, args.max_distance, args.max_bucket)
        print(json.dumps({"dedup_blocking": info}), flush=True)
        pairs = pairs.withColumn("event_timestamp", F.lit(event))
        content = list(pairs.columns)
        pairs = pairs.withColumns({"ingested_at": F.lit(run_at), "ingest_run_id": F.lit(run_id)}).withColumn(
            "record_hash", record_hash(content)
        )
        spark.sql(f"""CREATE TABLE IF NOT EXISTS {table} (
    level STRING NOT NULL COMMENT 'isic_id, sha256 or dhash', image_key_a STRING NOT NULL,
    image_key_b STRING NOT NULL, isic_id_a STRING NOT NULL, isic_id_b STRING NOT NULL,
    dataset_a STRING NOT NULL, dataset_b STRING NOT NULL, distance INT COMMENT 'dHash bits (sha256: 0)',
    event_timestamp TIMESTAMP NOT NULL, ingested_at TIMESTAMP NOT NULL, ingest_run_id STRING NOT NULL,
    record_hash STRING NOT NULL
) USING iceberg PARTITIONED BY (level) COMMENT 'Silver: duplicate pairs across and within sources'
TBLPROPERTIES ('format-version' = '2', 'write.parquet.compression-codec' = 'zstd')""")
        props = {
            "job": "source-dedup",
            "ingest-run-id": run_id,
            "source-tables": lineage(spark, [f"{ns}.source_images", hashes, args.bronze]),
        }
        result = upsert(spark, table, conform(spark, pairs, table), KEYS, run_id, delete_missing=True, properties=props)
        written = spark.table(table)
        by_pair = {
            f"{r.level} {r.dataset_a}/{r.dataset_b}": r["count"]
            for r in written.groupBy("level", "dataset_a", "dataset_b").count().collect()
        }

        lesions = images.select("isic_id", "lesion_id")
        la = lesions.select(F.col("isic_id").alias("isic_id_a"), F.col("lesion_id").alias("lesion_a"))
        lb = lesions.select(F.col("isic_id").alias("isic_id_b"), F.col("lesion_id").alias("lesion_b"))
        same = (
            written.join(la, "isic_id_a")
            .join(lb, "isic_id_b")
            .withColumn("same", F.coalesce(F.col("lesion_a") == F.col("lesion_b"), F.lit(False)))
            .groupBy("level", "dataset_a", "dataset_b", "same")
            .count()
            .collect()
        )
        same_lesion = {}
        for r in same:
            entry = same_lesion.setdefault(f"{r.level} {r.dataset_a}/{r.dataset_b}", {"same_lesion": 0, "other": 0})
            entry["same_lesion" if r.same else "other"] += r["count"]

        known = []
        if spark.catalog.tableExists("lake.silver.isic_image_duplicates") and ns.startswith("lake."):
            for r in (
                spark.table("lake.silver.isic_image_duplicates").select("isic_id", "duplicate_of_isic_id").collect()
            ):
                lo, hi = sorted([r.isic_id, r.duplicate_of_isic_id])
                found = (
                    written.filter((F.col("isic_id_a") == lo) & (F.col("isic_id_b") == hi))
                    .select("level", "distance")
                    .collect()
                )
                known.append({"pair": [lo, hi], "found": [f"{f.level}:{f.distance}" for f in found]})

        overlap = spark.table(f"{ns}.source_lesion_overlap").select("lesion_id")
        on_lesion = s.join(overlap, "lesion_id", "left_semi")
        m = on_lesion.filter("primary_dataset = 'milk10k'").select(
            "lesion_id", F.col("isic_id").alias("m_id"), F.col("dhash").alias("m_hash"), "modality"
        )
        h = on_lesion.filter("primary_dataset != 'milk10k'").select(
            "lesion_id", F.col("isic_id").alias("h_id"), F.col("dhash").alias("h_hash")
        )
        nearest = (
            m.join(h, "lesion_id")
            .withColumn("d", hamming(F.col("m_hash"), F.col("h_hash")))
            .groupBy("lesion_id", "m_id", "modality")
            .agg(F.min("d").alias("d"))
        )
        buckets = nearest.withColumn(
            "bucket",
            F.when(F.col("d") <= args.max_distance, f"0-{args.max_distance}")
            .when(F.col("d") <= 16, f"{args.max_distance + 1}-16")
            .otherwise("17-64"),
        )
        lesion_check = {
            f"{r.modality} {r.bucket}": r["count"] for r in buckets.groupBy("modality", "bucket").count().collect()
        }
        report = {
            "job": "source-dedup",
            "run_id": run_id,
            "bands": args.bands,
            "max_distance": args.max_distance,
            "max_bucket": args.max_bucket,
            "images_with_hash": s.count(),
            **info,
            "pairs_by_level_and_sources": by_pair,
            "pairs_same_lesion_or_other": same_lesion,
            "known_sample_duplicates": known,
            "milk10k_images_on_shared_lesions_nearest_other_source_distance": lesion_check,
            "table": result,
        }
        text = json.dumps(report, indent=2, default=str)
        print(text)
        if args.reports.is_dir():
            for sub, name in (("runs", f"source-dedup-{run_at:%Y%m%dT%H%M%SZ}.json"), ("sources", "dedup-report.json")):
                (args.reports / sub).mkdir(exist_ok=True)
                (args.reports / sub / name).write_text(text + "\n")
        return 0
    finally:
        spark.stop()


if __name__ == "__main__":
    sys.exit(main())
