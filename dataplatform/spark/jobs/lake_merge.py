"""Idempotent writes to Iceberg tables, shared by the bronze, silver and gold jobs.

- `record_hash`: sha256 of the business columns (+ event_timestamp); lineage columns are left out.
- `upsert`: merge only the rows that are new or changed (left-anti join on key + record_hash) and, for derived
  tables, delete rows whose key left the source. Nothing to do -> nothing written, no snapshot.
- `append_versions`: insert-only versions for gold (a row per entity and feature state; history kept for
  point-in-time joins). An unchanged feature state -> nothing written.
- Table-level lineage (owner decision, batch design §9.3): `properties` become Iceberg snapshot summary properties
  of the commit, through the session settings `spark.sql.iceberg.snapshot-property.<key>`.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from pyspark.sql import DataFrame, SparkSession
from pyspark.sql import functions as F
from pyspark.sql.window import Window

SEPARATOR = "\x1f"  # unit separator: cannot occur in the source values
NULL_MARK = "\x00"
SNAPSHOT_PROPERTY = "spark.sql.iceberg.snapshot-property."
LINEAGE_COLUMNS = ("ingested_at", "ingest_run_id", "record_hash")


def record_hash(columns: list[str]):
    parts = [F.coalesce(F.col(c).cast("string"), F.lit(NULL_MARK)) for c in columns]
    return F.sha2(F.concat_ws(SEPARATOR, *parts), 256)


def snapshot_ids(spark: SparkSession, table: str) -> list[int]:
    rows = spark.sql(f"SELECT snapshot_id FROM {table}.snapshots ORDER BY committed_at").collect()
    return [row.snapshot_id for row in rows]


def current_snapshot(spark: SparkSession, table: str) -> int | None:
    ids = snapshot_ids(spark, table)
    return ids[-1] if ids else None


def lineage(spark: SparkSession, tables: list[str]) -> str:
    """`lake.bronze.x@<snapshot id>,...`: the source tables of a write, as read."""
    return ",".join(f"{t}@{current_snapshot(spark, t)}" for t in tables)


@contextmanager
def snapshot_properties(spark: SparkSession, properties: dict[str, str] | None) -> Iterator[None]:
    keys = [SNAPSHOT_PROPERTY + k for k in (properties or {})]
    for key, value in zip(keys, (properties or {}).values(), strict=True):
        spark.conf.set(key, value)
    try:
        yield
    finally:
        for key in keys:
            spark.conf.unset(key)


def upsert(
    spark: SparkSession,
    table: str,
    source: DataFrame,
    keys: list[str],
    run_id: str,
    *,
    delete_missing: bool = False,
    properties: dict[str, str] | None = None,
    source_once: bool = False,
) -> dict:
    """Merge the rows that are new or changed; with delete_missing, also delete target rows whose key is not in
    the source. Nothing to do -> no write and no snapshot. `source` must carry record_hash and ingested_at.

    source_once: compute the source a single time (local checkpoint) for the delta and the final count. Without it
    the count after the merge computes the source again, which for the image jobs reads and decodes every image of
    the chunk a second time."""
    before = snapshot_ids(spark, table)
    if source_once:
        source = source.localCheckpoint(eager=True)
    target_all = spark.table(table)
    target = target_all.select(*keys, "record_hash")
    # localCheckpoint cuts the lineage to the target table: Spark 4.1 cannot plan a MERGE whose source still
    # references the target ("No plan for TableReference"), and the delta must not change while it is merged.
    delta = (
        source.join(target, on=[*keys, "record_hash"], how="left_anti")
        .withColumn("_op", F.lit("upsert"))
        .localCheckpoint(eager=True)
    )
    changed = delta.join(target.select(*keys), on=keys, how="left_semi").count()
    total_delta = delta.count()
    deleted = 0
    if delete_missing:
        gone = (
            target_all.join(source.select(*keys), on=keys, how="left_anti")
            .select(*source.columns)
            .withColumn("_op", F.lit("delete"))
            .localCheckpoint(eager=True)
        )
        deleted = gone.count()
        if deleted:
            delta = delta.unionByName(gone)
    if total_delta or deleted:
        view = f"merge_delta_{run_id.replace('-', '')}"
        delta.createOrReplaceTempView(view)
        on = " AND ".join(f"t.{k} = s.{k}" for k in keys)
        assignments = ", ".join(f"t.{c} = s.{c}" for c in source.columns if c != "ingested_at")
        columns = ", ".join(source.columns)
        values = ", ".join(f"s.{c}" for c in source.columns)
        with snapshot_properties(spark, properties):
            spark.sql(
                f"MERGE INTO {table} t USING {view} s ON {on} "
                "WHEN MATCHED AND s._op = 'delete' THEN DELETE "
                f"WHEN MATCHED THEN UPDATE SET {assignments} "
                f"WHEN NOT MATCHED AND s._op = 'upsert' THEN INSERT ({columns}) VALUES ({values})"
            )
        spark.catalog.dropTempView(view)
    after = snapshot_ids(spark, table)
    source_rows = source.count()
    return {
        "table": table,
        "source_rows": source_rows,
        "inserted": total_delta - changed,
        "updated": changed,
        "deleted": deleted,
        "unchanged": source_rows - total_delta,
        "merge": "written" if (total_delta or deleted) else "skipped (no new, changed or deleted rows)",
        "table_rows": spark.table(table).count(),
        "snapshots_before": len(before),
        "snapshots_after": len(after),
        "current_snapshot_before": before[-1] if before else None,
        "current_snapshot_after": after[-1] if after else None,
    }


def append_versions(
    spark: SparkSession,
    table: str,
    source: DataFrame,
    entity_keys: list[str],
    *,
    properties: dict[str, str] | None = None,
) -> dict:
    """Gold: append a row per entity whose feature state (record_hash) differs from its latest row in the table.
    Rows are never updated or deleted; the latest row of an entity is the one with the newest
    (event_timestamp, ingested_at)."""
    before = snapshot_ids(spark, table)
    target = spark.table(table)
    latest = (
        target.withColumn(
            "_rank",
            F.row_number().over(
                Window.partitionBy(*entity_keys).orderBy(F.col("event_timestamp").desc(), F.col("ingested_at").desc())
            ),
        )
        .filter("_rank = 1")
        .select(*entity_keys, "record_hash")
    )
    new_rows = source.join(latest, on=[*entity_keys, "record_hash"], how="left_anti").localCheckpoint(eager=True)
    appended = new_rows.count()
    if appended:
        writer = new_rows.select(*source.columns).writeTo(table)
        for key, value in (properties or {}).items():
            writer = writer.option(f"snapshot-property.{key}", value)
        writer.append()
    after = snapshot_ids(spark, table)
    source_rows = source.count()
    return {
        "table": table,
        "source_rows": source_rows,
        "appended_versions": appended,
        "unchanged": source_rows - appended,
        "write": "appended" if appended else "skipped (no changed feature state)",
        "table_rows": spark.table(table).count(),
        "snapshots_before": len(before),
        "snapshots_after": len(after),
        "current_snapshot_before": before[-1] if before else None,
        "current_snapshot_after": after[-1] if after else None,
    }


def conform(spark: SparkSession, frame: DataFrame, table: str) -> DataFrame:
    """Re-create the frame with the table's column order, types and nullability; a NULL in a required column
    fails here, before any write."""
    schema = spark.table(table).schema
    ordered = frame.select([F.col(field.name).cast(field.dataType) for field in schema])
    return spark.createDataFrame(ordered.rdd, schema, verifySchema=True)
