"""Versioned Parquet snapshot of the multi-source gold, readable without the catalog (docs/multi-source.md).

For each gold table (source_gold_ddl.COLUMNS) the job pins the table's current Iceberg snapshot, keeps the latest
row per entity (as the feature store sees it), and writes Parquet files under <out>/<version>/<table>/. Then it
writes <out>/<version>/manifest.json: the row counts, the schema with a role per column, the sha256 and size of
every file, the pinned snapshot ids and the silver tables each gold snapshot was built from, and the non-null count
of every column per dataset. The manifest is written last, so a folder without one is an unfinished export. The
version is derived from the pinned snapshot ids: the same gold gives the same version, and an export that exists is
not written again.

Files are written from the driver (pyarrow, zstd), so their names and checksums are known without listing a bucket:
s3:// (MinIO, local), gs:// (GCS JSON API with the pod's Workload Identity token) or file://.

Usage (job image): spark-submit gold_export.py [--namespace lake.gold] --out s3://lakehouse/exports/gold
    [--rows-per-file 200000]
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import sys
import urllib.parse
import urllib.request
from datetime import UTC, datetime
from pathlib import Path

from catalog_session import catalog_session
from lake_merge import current_snapshot
from pyspark.sql import Window
from pyspark.sql import functions as F
from source_gold_ddl import BUILD_TABLE, COLUMN_NOTES, KEY_SEPARATOR, KEYS, column_names, roles
from source_image_stats import Reader, gcs_token

FORMAT = 1
LICENCE = (
    "Derived from ISIC Archive images and metadata; each row keeps its own licence (licence column). "
    "Non-commercial research use for CC-BY-NC rows, with attribution to the source datasets."
)
NOTES = [
    "missing_by_dataset gives, per column, the rows without a value; lesion_pair_features holds every pair of silver "
    "lesion_image_pairs (key lesion_id, clinical_isic_id), with empty statistics where an image has none "
    "(has_stats false).",
    "Each table holds the entities of its latest gold build only (tables.<name>.build); latest_rows_not_in_build "
    "counts the entities of earlier builds left out. Their history stays in the gold tables.",
    "fitzpatrick_skin_type: only where the source records it; see non_null_by_dataset (milk10k has none).",
    "Columns with the role not_a_feature can stand in for the label, the split or the source: keep them out of "
    "model inputs.",
    "Research data, not for diagnosis.",
]


def version_of(snapshots: dict[str, int | None]) -> str:
    text = ",".join(f"{t}@{s}" for t, s in sorted(snapshots.items()))
    return "gold-" + hashlib.sha256(text.encode()).hexdigest()[:12]


class Store:
    """Writes and checks objects by URI (s3://, gs://, file://); reads go through source_image_stats.Reader."""

    def __init__(self) -> None:
        self.reader = Reader()
        self._s3 = None

    def s3(self):
        if self._s3 is None:
            import boto3
            from botocore.config import Config

            self._s3 = boto3.client(
                "s3",
                endpoint_url=os.environ["S3_ENDPOINT"],
                region_name=os.environ.get("AWS_REGION", "us-east-1"),
                config=Config(s3={"addressing_style": "path"}),
            )
        return self._s3

    def write(self, uri: str, data: bytes, content_type: str) -> None:
        scheme, _, rest = uri.partition("://")
        bucket, _, key = rest.partition("/")
        if scheme == "s3":
            self.s3().put_object(Bucket=bucket, Key=key, Body=data, ContentType=content_type)
        elif scheme == "gs":
            url = (
                f"https://storage.googleapis.com/upload/storage/v1/b/{urllib.parse.quote(bucket)}/o"
                f"?uploadType=media&name={urllib.parse.quote(key, safe='')}"
            )
            headers = {"Authorization": f"Bearer {gcs_token()}", "Content-Type": content_type}
            with urllib.request.urlopen(urllib.request.Request(url, data, headers, method="POST"), timeout=300):
                pass
        elif scheme == "file":
            path = Path("/" + rest.lstrip("/"))
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        else:
            raise ValueError(f"unsupported URI scheme {scheme!r}")

    def exists(self, uri: str) -> bool:
        try:
            self.reader.read(uri)
            return True
        except Exception:  # noqa: BLE001 - any read failure means not there (a missing key, a 404)
            return False


def latest_rows(spark, table: str, snapshot: int | None, keys: list[str]):
    frame = spark.sql(f"SELECT * FROM {table} VERSION AS OF {snapshot}") if snapshot else spark.table(table)
    order = Window.partitionBy(*keys).orderBy(F.col("event_timestamp").desc(), F.col("ingested_at").desc())
    return frame.withColumn("_n", F.row_number().over(order)).filter("_n = 1").drop("_n")


def counts_by_dataset(arrow) -> tuple[dict, dict, dict]:
    """Per dataset: its rows, the non-null count of every column, and the columns with missing values and how many
    (rows minus non-null), so a gap such as the pairs without statistics shows without arithmetic."""
    frame = arrow.to_pandas()
    rows, non_null, missing = {}, {}, {}
    for dataset, group in frame.groupby("dataset", dropna=False):
        name, n = str(dataset), len(group)
        counts = {c: int(v) for c, v in group.notna().sum().items() if c != "dataset"}
        rows[name], non_null[name] = n, counts
        missing[name] = {c: n - v for c, v in counts.items() if v < n}
    return rows, non_null, missing


def table_exists(spark, table: str) -> bool:
    return spark.catalog.tableExists(table)


def latest_build(spark, builds_table: str, snapshot: int | None, name: str):
    """The latest build of one gold table in build_entities (pinned snapshot): (build_id, built_at, members) or None
    when the table has no build record (a gold written before the record existed)."""
    if not snapshot:
        return None
    frame = spark.sql(f"SELECT * FROM {builds_table} VERSION AS OF {snapshot}").filter(F.col("table_name") == name)
    last = (
        frame.select("build_id", "built_at").distinct().orderBy(F.col("built_at").desc(), F.col("build_id").desc())
    ).first()
    if last is None:
        return None
    return last.build_id, last.built_at, frame.filter(F.col("build_id") == last.build_id).select("entity_key")


def parquet_bytes(arrow) -> bytes:
    import pyarrow.parquet as pq

    buffer = io.BytesIO()
    pq.write_table(arrow, buffer, compression="zstd")
    return buffer.getvalue()


def source_tables(spark, table: str, snapshot: int | None) -> str | None:
    """The silver tables and snapshots the gold snapshot was built from (its snapshot property)."""
    if not snapshot:
        return None
    row = spark.sql(f"SELECT summary FROM {table}.snapshots WHERE snapshot_id = {snapshot}").first()
    return (row.summary or {}).get("source-tables") if row else None


def export(spark, namespace: str, out: str, rows_per_file: int, store: Store | None = None) -> dict:
    store = store or Store()
    names = list(KEYS)
    snapshots = {name: current_snapshot(spark, f"{namespace}.{name}") for name in names}
    builds_table = f"{namespace}.{BUILD_TABLE}"
    builds_snapshot = current_snapshot(spark, builds_table) if table_exists(spark, builds_table) else None
    pinned = {f"{namespace}.{n}": s for n, s in snapshots.items()}
    if builds_snapshot:  # a gold without a build record keeps the version it had
        pinned[builds_table] = builds_snapshot
    version = version_of(pinned)
    base = f"{out.rstrip('/')}/{version}"
    if store.exists(f"{base}/manifest.json"):
        return {"version": version, "uri": base, "written": False}
    tables = {}
    for name in names:
        table = f"{namespace}.{name}"
        frame = latest_rows(spark, table, snapshots[name], KEYS[name]).select(*column_names(name))
        build, dropped = latest_build(spark, builds_table, builds_snapshot, name), None
        if build:  # only the entities of the latest build: an entity that left silver keeps its history in gold
            latest = frame.count()
            key = F.concat_ws(KEY_SEPARATOR, *KEYS[name])
            frame = frame.join(build[2], key == F.col("entity_key"), "left_semi")
        arrow = frame.orderBy(*KEYS[name]).toArrow()
        if build:
            dropped = latest - arrow.num_rows
        files = []
        for part, start in enumerate(range(0, max(arrow.num_rows, 1), rows_per_file)):
            chunk = arrow.slice(start, rows_per_file)
            data = parquet_bytes(chunk)
            rel = f"{name}/part-{part:05d}.parquet"
            store.write(f"{base}/{rel}", data, "application/vnd.apache.parquet")
            files.append(
                {"path": rel, "rows": chunk.num_rows, "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}
            )
        role = roles(name)
        rows_by, non_null, missing = counts_by_dataset(arrow)
        tables[name] = {
            "rows": arrow.num_rows,
            "entity_keys": KEYS[name],
            "files": files,
            "schema": [
                {
                    "name": f.name,
                    "type": str(f.type),
                    "nullable": f.nullable,
                    "role": role[f.name],
                    **({"note": COLUMN_NOTES[f.name]} if f.name in COLUMN_NOTES else {}),
                }
                for f in arrow.schema
            ],
            "rows_by_dataset": rows_by,
            "non_null_by_dataset": non_null,
            "missing_by_dataset": missing,
            "source_snapshot": {"table": table, "snapshot_id": snapshots[name]},
            "build": (
                {"build_id": build[0], "built_at": str(build[1]), "latest_rows_not_in_build": dropped}
                if build
                else None
            ),
            "built_from": source_tables(spark, table, snapshots[name]),
        }
    manifest = {
        "format": FORMAT,
        "version": version,
        "created_at": datetime.now(UTC).replace(microsecond=0).isoformat(),
        "namespace": namespace,
        "build_snapshot": {"table": builds_table, "snapshot_id": builds_snapshot},
        "tables": tables,
        "licence": LICENCE,
        "notes": NOTES,
    }
    store.write(f"{base}/manifest.json", (json.dumps(manifest, indent=2) + "\n").encode(), "application/json")
    return {"version": version, "uri": base, "written": True, "rows": {n: t["rows"] for n, t in tables.items()}}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--namespace", default="lake.gold")
    parser.add_argument("--out", required=True, help="s3://, gs:// or file:// folder; the version folder goes in it")
    parser.add_argument("--rows-per-file", type=int, default=200_000)
    args = parser.parse_args()
    spark = catalog_session("gold-export", [args.namespace])
    try:
        print(json.dumps({"gold_export": export(spark, args.namespace, args.out, args.rows_per_file)}), flush=True)
        return 0
    finally:
        spark.stop()


if __name__ == "__main__":
    sys.exit(main())
