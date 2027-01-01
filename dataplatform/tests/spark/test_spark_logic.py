"""Spark logic of the batch jobs on small DataFrames: the shared MERGE helper (insert, update, delete, no-op without
a snapshot), gold versioning, the silver dedup and diagnosis mapping, and the Spark twin of a pure rule.
Runs in the job image only (see conftest.py)."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
T0 = datetime(2018, 8, 14, tzinfo=UTC)
T1 = datetime(2026, 12, 17, tzinfo=UTC)


def rows_frame(spark, rows, run_at=T0):
    from lake_merge import record_hash
    from pyspark.sql import functions as F

    frame = spark.createDataFrame(rows, "id string, value int, event_timestamp timestamp")
    return frame.withColumn("record_hash", record_hash(["id", "value", "event_timestamp"])).withColumn(
        "ingested_at", F.lit(run_at)
    )


def test_upsert_inserts_updates_deletes_and_skips(spark):
    from lake_merge import upsert

    spark.sql("CREATE NAMESPACE IF NOT EXISTS lake.t")
    spark.sql(
        "CREATE TABLE lake.t.upsert (id string, value int, event_timestamp timestamp, record_hash string, "
        "ingested_at timestamp) USING iceberg"
    )
    first = upsert(spark, "lake.t.upsert", rows_frame(spark, [("a", 1, T0), ("b", 2, T0), ("c", 3, T0)]), ["id"], "r1")
    assert (first["inserted"], first["updated"], first["snapshots_after"]) == (3, 0, 1)

    same = upsert(
        spark, "lake.t.upsert", rows_frame(spark, [("a", 1, T0), ("b", 2, T0), ("c", 3, T0)], T1), ["id"], "r2"
    )
    assert same["merge"].startswith("skipped") and same["snapshots_after"] == 1

    changed = upsert(
        spark, "lake.t.upsert", rows_frame(spark, [("a", 1, T0), ("b", 20, T0)], T1), ["id"], "r3", delete_missing=True
    )
    assert (changed["inserted"], changed["updated"], changed["deleted"]) == (0, 1, 1)
    assert changed["snapshots_after"] == 2  # update and delete in one MERGE
    table = {r.id: r for r in spark.table("lake.t.upsert").collect()}
    assert set(table) == {"a", "b"} and table["b"].value == 20
    assert table["b"].ingested_at.year == 2018  # the update keeps the first ingested_at (T0), not T1


def test_upsert_with_source_once_computes_its_source_a_single_time(spark):
    """The image jobs' source is a mapInPandas that reads and decodes every image: without source_once the count
    after the merge runs it a second time."""
    from lake_merge import upsert

    spark.sql("CREATE NAMESPACE IF NOT EXISTS lake.t")
    spark.sql(
        "CREATE TABLE lake.t.once (id string, value int, event_timestamp timestamp, record_hash string, "
        "ingested_at timestamp) USING iceberg"
    )
    for table_rows, once, computed in (([("a", 1, T0), ("b", 2, T0)], False, 4), ([("c", 3, T0)], True, 1)):
        seen = spark.sparkContext.accumulator(0)

        def body(batches, seen=seen):
            for batch in batches:
                seen.add(len(batch))
                yield batch

        base = rows_frame(spark, table_rows)
        source = base.mapInPandas(body, base.schema)
        result = upsert(spark, "lake.t.once", source, ["id"], f"once{once}", source_once=once)
        assert result["inserted"] == result["source_rows"] == len(table_rows)
        assert seen.value == computed  # each row computed twice without it, once with it


def test_append_versions_keeps_history_and_skips_unchanged(spark):
    from lake_merge import append_versions

    spark.sql("CREATE NAMESPACE IF NOT EXISTS lake.t")
    spark.sql(
        "CREATE TABLE lake.t.versions (id string, value int, event_timestamp timestamp, record_hash string, "
        "ingested_at timestamp) USING iceberg"
    )
    first = append_versions(spark, "lake.t.versions", rows_frame(spark, [("a", 1, T0), ("b", 2, T0)]), ["id"])
    assert first["appended_versions"] == 2
    again = append_versions(spark, "lake.t.versions", rows_frame(spark, [("a", 1, T0), ("b", 2, T0)], T1), ["id"])
    assert again["appended_versions"] == 0 and again["snapshots_after"] == again["snapshots_before"]
    newer = append_versions(spark, "lake.t.versions", rows_frame(spark, [("a", 1, T0), ("b", 5, T1)], T1), ["id"])
    assert newer["appended_versions"] == 1
    assert sorted((r.id, r.value) for r in spark.table("lake.t.versions").collect()) == [("a", 1), ("b", 2), ("b", 5)]


def bronze_tables(spark, images):
    """Minimal bronze tables for silver.build_images: (isic_id, lesion_id, sha256, diagnosis_3) per image."""
    spark.sql("CREATE NAMESPACE IF NOT EXISTS lake.bronze")
    for table in ("isic_image_objects", "isic_metadata"):
        spark.sql(f"DROP TABLE IF EXISTS lake.bronze.{table}")
    common = "dataset_id string, isic_id string, lesion_id string, patient_id string, event_timestamp timestamp"
    objects = spark.createDataFrame(
        [
            ("ds", i, lesion, None, T0, "src", f"s3://raw/{i}", i, 1, sha, "CC-BY-NC", "x", "y")
            for i, lesion, sha, _ in images
        ],
        f"{common}, source_dataset string, object_uri string, object_key string, bytes long, sha256 string, "
        "licence string, licence_level string, attribution string",
    )
    metadata = spark.createDataFrame(
        [
            ("ds", i, lesion, None, T0, "Male", 40, "Head and neck", "Benign", "Benign melanocytic proliferations", d3)
            for i, lesion, _, d3 in images
        ],
        f"{common}, sex string, age_approx int, anatom_site_1 string, diagnosis_1 string, diagnosis_2 string, "
        "diagnosis_3 string",
    )
    objects.writeTo("lake.bronze.isic_image_objects").using("iceberg").create()
    metadata.writeTo("lake.bronze.isic_metadata").using("iceberg").create()


def test_silver_dedup_keeps_the_lowest_isic_id_and_maps_diagnoses(spark):
    import silver

    bronze_tables(
        spark,
        [
            ("ISIC_0000003", "IL_1", "aa", "Nevus"),
            ("ISIC_0000001", "IL_1", "aa", "Nevus"),
            ("ISIC_0000002", "IL_2", "bb", "Nevus"),
        ],
    )
    mapping = silver.diagnosis_map_frame(spark, ROOT / "reference" / "diagnosis_map.csv")
    kept, dropped, stats = silver.build_images(spark, mapping)
    assert sorted(r.isic_id for r in kept.collect()) == ["ISIC_0000001", "ISIC_0000002"]
    (row,) = dropped.collect()
    assert (row.isic_id, row.duplicate_of_isic_id, row.same_lesion, row.same_labels) == (
        "ISIC_0000003",
        "ISIC_0000001",
        True,
        True,
    )
    assert stats["dup_sha256_rows_dropped"] == 1 and stats["silver_images"] == 2
    first = kept.filter("isic_id = 'ISIC_0000001'").first()
    assert (first.sex, first.anatom_site_general, first.diagnosis_ham7, first.diagnosis_milk11) == (
        "male",
        "head_neck",
        "nv",
        "NV",
    )
    assert first.is_malignant is False


def test_silver_stops_on_a_diagnosis_missing_from_the_map(spark):
    import silver

    bronze_tables(spark, [("ISIC_0000001", "IL_1", "aa", "Something new")])
    mapping = silver.diagnosis_map_frame(spark, ROOT / "reference" / "diagnosis_map.csv")
    with pytest.raises(SystemExit, match="no row for"):
        silver.build_images(spark, mapping)


def test_silver_full_counts_unmapped_diagnoses_and_drops_the_extra_metadata_columns(spark):
    """--full (the archive snapshot): an unmapped diagnosis keeps NULL classes; the snapshot-only metadata columns
    (fitzpatrick_skin_type clashes with the clinic column) do not reach silver."""
    import silver

    bronze_tables(spark, [("ISIC_0000001", "IL_1", "aa", "Something new"), ("ISIC_0000002", "IL_2", "bb", "Nevus")])
    spark.sql("ALTER TABLE lake.bronze.isic_metadata ADD COLUMNS (fitzpatrick_skin_type string, rcm_case_id string)")
    mapping = silver.diagnosis_map_frame(spark, ROOT / "reference" / "diagnosis_map.csv")
    kept, _, stats = silver.build_images(spark, mapping, full=True)
    assert stats["unmapped_diagnosis_rows"] == 1
    assert {r.isic_id: r.diagnosis_ham7 for r in kept.collect()} == {"ISIC_0000001": None, "ISIC_0000002": "nv"}
    assert not {"fitzpatrick_skin_type", "rcm_case_id"} & set(kept.columns)


def test_silver_full_ddl_only_relaxes_the_diagnosis_columns():
    import silver

    default, full = silver.build_ddl(), silver.build_ddl(full=True)
    assert default == silver.DDL
    for table in (silver.IMAGES, silver.JOINED):
        assert "    diagnosis_ham7 STRING NOT NULL" in default[table]
        assert "    diagnosis_ham7 STRING NOT NULL" not in full[table]
        assert full[table].replace(" NOT NULL", "") == default[table].replace(" NOT NULL", "")
        assert "    isic_id STRING NOT NULL" in full[table]


def test_bronze_full_refuses_unknown_or_missing_snapshot_columns(spark):
    import bronze_full

    columns = ", ".join(f"{name} string" for name in bronze_full.METADATA_TYPES)
    bronze_full.check_metadata_columns(spark.createDataFrame([], columns))
    with pytest.raises(SystemExit, match=r"unknown columns \['new_field'\], missing columns \[\]"):
        bronze_full.check_metadata_columns(spark.createDataFrame([], columns + ", new_field string"))
    with pytest.raises(SystemExit, match=r"missing columns \['sex'\]"):
        bronze_full.check_metadata_columns(spark.createDataFrame([], columns.replace("sex string, ", "")))


def test_spark_site_general_matches_the_pure_rule(spark):
    import batch_rules
    import silver

    values = ["Head and neck", "Lower extremity", "Anogenital region", "Trunk", "", None]
    frame = spark.createDataFrame([(v,) for v in values], "site string")
    result = [r.s for r in frame.select(silver.site_general("site").alias("s")).collect()]
    assert result == [batch_rules.site_general(v) for v in values]


def test_conform_refuses_null_in_a_required_column(spark):
    from lake_merge import conform

    spark.sql("CREATE NAMESPACE IF NOT EXISTS lake.t")
    spark.sql("CREATE TABLE lake.t.required (id string NOT NULL, value int) USING iceberg")
    frame = spark.createDataFrame([(None, 1)], "id string, value int")
    with pytest.raises(Exception, match="(?i)null"):
        conform(spark, frame, "lake.t.required").collect()
