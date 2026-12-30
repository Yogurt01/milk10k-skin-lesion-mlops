"""Image statistics of every silver image, read from MinIO, into lake.silver.image_stats.

Statistics (STATS_VERSION 1; docs/batch-design.md, section 4.2): size and aspect ratio, file bytes, mean and std of
R, G, B, luminance mean and std, HSV saturation mean, sharpness (variance of the 4-neighbour Laplacian of the
luminance), dark-border ratio (share of pixels darker than 20 in a 20-pixel frame: dermoscope vignetting) and a
64-bit difference hash (near-duplicates). Images larger than MAX_SIDE on their long side are decoded smaller first
(JPEG draft mode, then a thumbnail), so statistics are comparable across packages and the cost per image is bounded.

Incremental: only (isic_id, sha256, STATS_VERSION) not yet in the table are computed; rows of images that left
silver are deleted. A re-run on unchanged input computes nothing and writes nothing. Each object is verified
against its sha256 before it is decoded.

Usage (job image): spark-submit --master local[4] image_stats.py
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import sys
import time
import uuid
from datetime import UTC, datetime

import numpy as np
from PIL import Image

STATS_VERSION = 1
HASH_VERSION = 3  # reduced_dhash; version 1 is the dHash of compute_stats, 2 had no minimum decode side
MIN_DECODE_SIDE = 64  # the reduced JPEG decode keeps at least this many pixels on its shorter side
MAX_SIDE = 1024
# The archive holds scans of 301,989,888 pixels, above Pillow's default bomb limit (178,956,970); JPEG draft
# mode decodes them at a fraction of their size. The images come from the ISIC Archive and are sha256-checked.
MAX_PIXELS = 1_000_000_000
Image.MAX_IMAGE_PIXELS = MAX_PIXELS
BORDER = 20
DARK = 20.0
LUMA = np.array([0.299, 0.587, 0.114], dtype=np.float32)
STATS_COLUMNS = [
    ("width", "int"),
    ("height", "int"),
    ("decoded_width", "int"),
    ("decoded_height", "int"),
    ("aspect_ratio", "double"),
    ("mean_r", "double"),
    ("mean_g", "double"),
    ("mean_b", "double"),
    ("std_r", "double"),
    ("std_g", "double"),
    ("std_b", "double"),
    ("luminance_mean", "double"),
    ("luminance_std", "double"),
    ("saturation_mean", "double"),
    ("sharpness", "double"),
    ("dark_border_ratio", "double"),
    ("dhash", "string"),
]


def difference_hash(image: Image.Image) -> str:
    """64-bit dHash as 16 hex digits: brightness gradient of a 9x8 greyscale thumbnail."""
    small = np.asarray(image.convert("L").resize((9, 8), Image.Resampling.LANCZOS), dtype=np.int16)
    bits = (small[:, 1:] > small[:, :-1]).ravel()
    return f"{int(''.join('1' if b else '0' for b in bits), 2):016x}"


def decoded_rgb(image: Image.Image) -> Image.Image:
    """The decode the statistics use: at most MAX_SIDE on the long side (JPEG draft mode, then a thumbnail), RGB."""
    width, height = image.size
    if max(width, height) > MAX_SIDE:
        image.draft("RGB", (MAX_SIDE, MAX_SIDE))
        # L and RGB: thumbnail first (the same values, band by band), so a huge greyscale scan is never expanded to
        # full-size RGB; other modes are converted first, as before
        if image.mode not in ("L", "RGB"):
            image = image.convert("RGB")
        image.thumbnail((MAX_SIDE, MAX_SIDE))
    return image.convert("RGB")


def reduced_dhash(data: bytes) -> dict:
    """Size and 64-bit dHash only (HASH_VERSION 3), from a reduced decode: a JPEG is decoded in greyscale at the
    largest DCT reduction (up to 1/8) that keeps at least MIN_DECODE_SIDE pixels on both sides (an image smaller than
    twice that is decoded at full size); other formats take the statistics' decode, so their hash equals the one of
    compute_stats (version 1)."""
    image = Image.open(io.BytesIO(data))
    width, height = image.size
    if image.format == "JPEG":
        image.draft("L", (MIN_DECODE_SIDE, MIN_DECODE_SIDE))
        small = image
    else:
        small = decoded_rgb(image)
    return {
        "width": width,
        "height": height,
        "decoded_width": small.size[0],
        "decoded_height": small.size[1],
        "dhash": difference_hash(small),
    }


def compute_stats(data: bytes) -> dict:
    """All statistics of one encoded image (pure function: bytes in, numbers out)."""
    image = Image.open(io.BytesIO(data))
    width, height = image.size
    rgb_image = decoded_rgb(image)
    rgb = np.asarray(rgb_image, dtype=np.float32)
    mean, std = rgb.mean(axis=(0, 1)), rgb.std(axis=(0, 1))
    luminance = rgb @ LUMA
    laplacian = (
        luminance[:-2, 1:-1]
        + luminance[2:, 1:-1]
        + luminance[1:-1, :-2]
        + luminance[1:-1, 2:]
        - 4 * luminance[1:-1, 1:-1]
    )
    border = np.concatenate(
        [
            luminance[:BORDER].ravel(),
            luminance[-BORDER:].ravel(),
            luminance[BORDER:-BORDER, :BORDER].ravel(),
            luminance[BORDER:-BORDER, -BORDER:].ravel(),
        ]
    )
    saturation = np.asarray(rgb_image.convert("HSV"), dtype=np.float32)[..., 1]
    return {
        "width": width,
        "height": height,
        "decoded_width": rgb.shape[1],
        "decoded_height": rgb.shape[0],
        "aspect_ratio": round(width / height, 6),
        "mean_r": float(mean[0]),
        "mean_g": float(mean[1]),
        "mean_b": float(mean[2]),
        "std_r": float(std[0]),
        "std_g": float(std[1]),
        "std_b": float(std[2]),
        "luminance_mean": float(luminance.mean()),
        "luminance_std": float(luminance.std()),
        "saturation_mean": float(saturation.mean()),
        "sharpness": float(laplacian.var()),
        "dark_border_ratio": float((border < DARK).mean()),
        "dhash": difference_hash(rgb_image),
    }


def stats_partition(batches):
    """mapInPandas body: one S3 client per Python worker; GET, verify sha256, compute."""
    import boto3
    from botocore.config import Config

    client = boto3.client(
        "s3",
        endpoint_url=os.environ["S3_ENDPOINT"],
        region_name=os.environ.get("AWS_REGION", "us-east-1"),
        config=Config(s3={"addressing_style": "path"}, retries={"max_attempts": 5, "mode": "standard"}),
    )
    for batch in batches:
        rows = []
        for record in batch.itertuples(index=False):
            data = client.get_object(Bucket="raw", Key=record.object_key)["Body"].read()
            if hashlib.sha256(data).hexdigest() != record.sha256:
                raise ValueError(f"{record.object_key}: sha256 differs from the manifest")
            rows.append({"isic_id": record.isic_id, "file_bytes": len(data), **compute_stats(data)})
        import pandas as pd

        yield pd.DataFrame(rows, columns=["isic_id", "file_bytes", *[name for name, _ in STATS_COLUMNS]])


def main() -> int:
    from lake_merge import conform, lineage, record_hash, snapshot_ids, snapshot_properties
    from lake_session import lake_session
    from pyspark.sql import functions as F

    table = "lake.silver.image_stats"
    images_table = "lake.silver.isic_images"
    stats_ddl = ",\n    ".join(f"{name} {kind.upper()} NOT NULL" for name, kind in STATS_COLUMNS)
    ddl = f"""
CREATE TABLE IF NOT EXISTS {table} (
    isic_id STRING NOT NULL COMMENT 'entity key: image',
    lesion_id STRING COMMENT 'entity key: lesion',
    patient_id STRING COMMENT 'entity key: patient',
    dataset_id STRING NOT NULL COMMENT 'partition',
    sha256 STRING NOT NULL COMMENT 'content the statistics were computed from',
    stats_version INT NOT NULL,
    file_bytes BIGINT NOT NULL,
    {stats_ddl},
    event_timestamp TIMESTAMP NOT NULL COMMENT 'release instant of the image (UTC)',
    ingested_at TIMESTAMP NOT NULL,
    ingest_run_id STRING NOT NULL,
    record_hash STRING NOT NULL
) USING iceberg PARTITIONED BY (dataset_id)
COMMENT 'Silver: statistics of each image file (decoded with Pillow). Derived from CC-BY-NC images.'
TBLPROPERTIES ('format-version' = '2', 'write.parquet.compression-codec' = 'zstd')
"""
    run_id = str(uuid.uuid4())
    run_at = datetime.now(UTC).replace(microsecond=0)
    spark = lake_session("image-stats")
    try:
        spark.sql(ddl)
        before = snapshot_ids(spark, table)
        images = spark.table(images_table).select(
            "isic_id", "lesion_id", "patient_id", "dataset_id", "sha256", "object_key", "event_timestamp"
        )
        done = spark.table(table).filter(F.col("stats_version") == STATS_VERSION).select("isic_id", "sha256")
        todo = images.join(done, ["isic_id", "sha256"], "left_anti").localCheckpoint(eager=True)
        stale = spark.table(table).join(images.select("isic_id", "sha256"), ["isic_id", "sha256"], "left_anti")
        n_todo, n_stale = todo.count(), stale.count()
        props = {"job": "image-stats", "ingest-run-id": run_id, "stats-version": str(STATS_VERSION)}
        elapsed = 0.0
        if n_todo:
            parts = max(4, min(64, n_todo // 500))
            schema = "isic_id string, file_bytes long, " + ", ".join(f"{n} {k}" for n, k in STATS_COLUMNS)
            started = time.perf_counter()
            computed = (
                todo.select("isic_id", "sha256", "object_key")
                .repartition(parts)
                .mapInPandas(stats_partition, schema)
                .localCheckpoint(eager=True)
            )
            elapsed = time.perf_counter() - started
            rows = todo.drop("object_key").join(computed, "isic_id").withColumn("stats_version", F.lit(STATS_VERSION))
            business = [c for c in rows.columns if c != "event_timestamp"]
            rows = (
                rows.withColumn("record_hash", record_hash([*business, "event_timestamp"]))
                .withColumn("ingested_at", F.lit(run_at))
                .withColumn("ingest_run_id", F.lit(run_id))
            )
            rows = conform(spark, rows, table)
            props["source-tables"] = lineage(spark, [images_table]) + ",s3://raw (objects verified by sha256)"
            with snapshot_properties(spark, props):
                rows.writeTo(table).append()
        if n_stale:
            stale.select("isic_id").createOrReplaceTempView("stale_stats")
            with snapshot_properties(spark, {**props, "source-tables": lineage(spark, [images_table])}):
                spark.sql(f"DELETE FROM {table} WHERE isic_id IN (SELECT isic_id FROM stale_stats)")
        after = snapshot_ids(spark, table)
        stats = spark.table(table)
        near = stats.groupBy("dhash").count().filter("count > 1")
        summary = {
            "job": "image-stats",
            "run_id": run_id,
            "images_in_silver": images.count(),
            "computed": n_todo,
            "deleted_stale": n_stale,
            "compute_seconds": round(elapsed, 1),
            "ms_per_image": round(1000 * elapsed / n_todo, 1) if n_todo else None,
            "table_rows": stats.count(),
            "near_duplicate_groups_dhash": near.count(),
            "images_in_near_duplicate_groups": near.agg(F.sum("count")).first()[0] or 0,
            "snapshots_before": len(before),
            "snapshots_after": len(after),
            "current_snapshot_before": before[-1] if before else None,
            "current_snapshot_after": after[-1] if after else None,
        }
        print(json.dumps(summary, indent=2))
        return 0
    finally:
        spark.stop()


if __name__ == "__main__":
    sys.exit(main())
