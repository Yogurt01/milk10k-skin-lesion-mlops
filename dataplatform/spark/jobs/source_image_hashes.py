"""sha256 and 64-bit dHash (HASH_VERSION of image_stats.py) of every multi-source image that can be read, into
<namespace>.source_image_hashes: the input of the dedup's sha256 and dHash levels.

Faster than the full statistics (source_image_stats.py): the sha256 is taken from the raw bytes, and the dHash from
a reduced decode (JPEG draft mode in greyscale, at least MIN_DECODE_SIDE pixels on the shorter side; other formats
as the statistics).

Written per chunk: every image has a fixed chunk (a hash of its isic_id modulo --chunks), and each chunk is merged
and committed on its own, so a stopped run keeps its finished chunks and a rerun computes only what is missing
(images already in the table with the current HASH_VERSION are skipped; a complete chunk is not read at all; a new
HASH_VERSION recomputes every image). Rows of images that left
silver.source_images are deleted once no chunk is left. A rerun on unchanged input reads no image and writes nothing.

Image origins as in source_image_stats.py: lake_object (s3:// MinIO or gs:// on GKE, sha256 checked against bronze)
and milk10k_folder (the MILK10k folder mounted read-only at --milk10k-root, local only).

Usage (job image): spark-submit source_image_hashes.py [--images lake.silver.source_images] [--namespace lake.silver]
    [--milk10k-root /milk10k] [--chunks 64] [--max-chunks N] [--partitions N]
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path

from image_stats import HASH_VERSION, reduced_dhash

KEYS = ["isic_id", "image_origin"]
HASH_COLUMNS = [
    ("width", "int"),
    ("height", "int"),
    ("decoded_width", "int"),
    ("decoded_height", "int"),
    ("dhash", "string"),
]


def hash_partition(batches):
    """mapInPandas body: read (thread pool, in chunks), verify the sha256 when bronze has one, hash."""
    from concurrent.futures import ThreadPoolExecutor

    import pandas as pd
    from source_image_stats import Reader, read_threads

    reader = Reader()
    names = ["isic_id", "image_origin", "chunk", "sha256", "file_bytes", *[n for n, _ in HASH_COLUMNS]]

    def fetch(record):
        data = reader.read(record.uri)
        digest = hashlib.sha256(data).hexdigest()
        if record.expected_sha256 and digest != record.expected_sha256:
            raise ValueError(f"{record.isic_id}: sha256 differs from bronze")
        return record, data, digest

    threads = read_threads()
    with ThreadPoolExecutor(max_workers=threads) as pool:
        for batch in batches:
            records = list(batch.itertuples(index=False))
            rows = []
            step = 4 * threads  # bounded bytes in memory, as in source_image_stats.py
            for start in range(0, len(records), step):
                for record, data, digest in pool.map(fetch, records[start : start + step]):
                    rows.append(
                        {
                            "isic_id": record.isic_id,
                            "image_origin": record.image_origin,
                            "chunk": record.chunk,
                            "sha256": digest,
                            "file_bytes": len(data),
                            **reduced_dhash(data),
                        }
                    )
            yield pd.DataFrame(rows, columns=names)


def ddl(table: str) -> str:
    cols = ",\n    ".join(f"{name} {kind.upper()}" for name, kind in HASH_COLUMNS)
    return f"""CREATE TABLE IF NOT EXISTS {table} (
    isic_id STRING NOT NULL, image_origin STRING NOT NULL COMMENT 'lake_object or milk10k_folder',
    chunk INT NOT NULL COMMENT 'pmod(xxhash64(isic_id), chunks): the unit of a commit',
    sha256 STRING NOT NULL, file_bytes BIGINT NOT NULL,
    {cols},
    hash_version INT NOT NULL,
    event_timestamp TIMESTAMP NOT NULL, ingested_at TIMESTAMP NOT NULL, ingest_run_id STRING NOT NULL,
    record_hash STRING NOT NULL
) USING iceberg COMMENT 'Silver: sha256 and dHash of the multi-source images that can be read (dedup input)'
TBLPROPERTIES ('format-version' = '2', 'write.parquet.compression-codec' = 'zstd')"""


def wanted_images(spark, images_table: str, milk10k_root: Path | None, chunks: int):
    """(isic_id, image_origin, uri, expected_sha256, chunk) of every image to hash, and the folder image count."""
    from pyspark.sql import functions as F
    from source_image_stats import milk10k_index

    images = spark.table(images_table).select("isic_id", "object_uri", "sha256")
    wanted = images.filter(F.col("object_uri").isNotNull()).select(
        "isic_id",
        F.lit("lake_object").alias("image_origin"),
        F.col("object_uri").alias("uri"),
        F.col("sha256").alias("expected_sha256"),
    )
    folder_images = 0
    if milk10k_root is not None:
        folder = spark.createDataFrame(sorted(milk10k_index(milk10k_root).items()), "isic_id string, path string")
        folder = folder.join(images.select("isic_id"), "isic_id", "left_semi")
        folder_images = folder.count()
        wanted = wanted.unionByName(
            folder.select(
                "isic_id",
                F.lit("milk10k_folder").alias("image_origin"),
                F.concat(F.lit("file://"), F.col("path")).alias("uri"),
                F.lit(None).cast("string").alias("expected_sha256"),
            )
        )
    return wanted.withColumn("chunk", F.pmod(F.xxhash64("isic_id"), F.lit(chunks)).cast("int")), folder_images


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--images", default="lake.silver.source_images")
    parser.add_argument("--namespace", default="lake.silver")
    parser.add_argument("--milk10k-root", type=Path, default=None)
    parser.add_argument("--chunks", type=int, default=64, help="fixed chunks of the image set (default 64)")
    parser.add_argument("--max-chunks", type=int, default=0, help="stop after N chunks (a timing run); 0: all")
    parser.add_argument("--partitions", type=int, default=0, help="read tasks per chunk (default: 4 per core)")
    parser.add_argument("--reports", type=Path, default=Path("/reports"))
    args = parser.parse_args()

    from catalog_session import catalog_session
    from lake_merge import conform, lineage, record_hash, upsert
    from pyspark.sql import functions as F

    table = f"{args.namespace}.source_image_hashes"
    run_id, run_at = str(uuid.uuid4()), datetime.now(UTC).replace(microsecond=0)
    spark = catalog_session("source-image-hashes", [args.namespace, args.images])
    try:
        here = Path(__file__).resolve()
        for module in ("image_stats.py", "source_image_stats.py"):  # imported by the Python workers
            spark.sparkContext.addPyFile(str(here.with_name(module)))
        spark.sql(ddl(table))
        event = spark.table(args.images).select(F.max("event_timestamp")).first()[0]
        wanted, folder_images = wanted_images(spark, args.images, args.milk10k_root, args.chunks)
        wanted = wanted.localCheckpoint(eager=True)
        current = spark.table(table).filter(F.col("hash_version") == HASH_VERSION).select(*KEYS)
        todo = wanted.join(current, KEYS, "left_anti").localCheckpoint(eager=True)
        per_chunk = {r.chunk: r["count"] for r in todo.groupBy("chunk").count().collect()}
        order = sorted(per_chunk)
        if args.max_chunks:
            order = order[: args.max_chunks]
        schema = "isic_id string, image_origin string, chunk int, sha256 string, file_bytes long, " + ", ".join(
            f"{n} {k}" for n, k in HASH_COLUMNS
        )
        parts = args.partitions or max(1, spark.sparkContext.defaultParallelism * 4)
        props = {"job": "source-image-hashes", "ingest-run-id": run_id, "source-tables": lineage(spark, [args.images])}
        done, images_done, started = [], 0, time.monotonic()
        for chunk in order:
            t0 = time.monotonic()
            computed = (
                todo.filter(F.col("chunk") == chunk)
                .repartition(parts)
                .mapInPandas(hash_partition, schema)
                .withColumns({"hash_version": F.lit(HASH_VERSION), "event_timestamp": F.lit(event)})
            )
            content = list(computed.columns)
            frame = computed.withColumns({"ingested_at": F.lit(run_at), "ingest_run_id": F.lit(run_id)}).withColumn(
                "record_hash", record_hash(content)
            )
            result = upsert(spark, table, conform(spark, frame, table), KEYS, f"{run_id}-{chunk}", properties=props)
            seconds = time.monotonic() - t0
            images_done += per_chunk[chunk]
            done.append(chunk)
            line = {
                "chunk": chunk,
                "images": per_chunk[chunk],
                "seconds": round(seconds, 1),
                "inserted": result["inserted"],
            }
            print("HASH_CHUNK " + json.dumps(line), flush=True)
        seconds = time.monotonic() - started
        remaining = sum(per_chunk.values()) - images_done
        pruned = 0
        if remaining == 0:
            gone = spark.table(table).join(wanted.select(*KEYS), KEYS, "left_anti").select(*KEYS)
            pruned = gone.count()
            if pruned:
                gone.localCheckpoint(eager=True).createOrReplaceTempView("hashes_gone")
                spark.sql(
                    f"DELETE FROM {table} t WHERE EXISTS (SELECT 1 FROM hashes_gone g "
                    "WHERE g.isic_id = t.isic_id AND g.image_origin = t.image_origin)"
                )
        written = spark.table(table)
        report = {
            "job": "source-image-hashes",
            "run_id": run_id,
            "hash_version": HASH_VERSION,
            "chunks": args.chunks,
            "chunks_written": len(done),
            "chunks_left": len(per_chunk) - len(done),
            "computed": images_done,
            "remaining": remaining,
            "seconds": round(seconds, 1),
            "ms_per_image": round(1000 * seconds / images_done, 1) if images_done else None,
            "milk10k_folder_images": folder_images,
            "pruned": pruned,
            "rows_by_origin": {r.image_origin: r["count"] for r in written.groupBy("image_origin").count().collect()},
            "table_rows": written.count(),
        }
        text = json.dumps(report, indent=2, default=str)
        print(text)
        if args.reports.is_dir():
            (args.reports / "runs").mkdir(exist_ok=True)
            (args.reports / "runs" / f"source-image-hashes-{run_at:%Y%m%dT%H%M%SZ}.json").write_text(text + "\n")
        return 0
    finally:
        spark.stop()


if __name__ == "__main__":
    sys.exit(main())
