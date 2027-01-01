"""Multi-source jobs on tiny frames (job image only): adapters and bronze checks, silver canonical rows, the map join
with the dataset override, the gate's unmapped count, pairs, lesion overlap, the three dedup levels, and gold."""

from __future__ import annotations

import csv
import io
from datetime import datetime
from pathlib import Path

import pytest

SNAPSHOT = [
    # isic_id, attribution, licence, image_type, lesion, patient, d1, d2, d3, day
    ("ISIC_0000001", "ViDIR Group", "CC-BY-NC", "dermoscopic", "IL_1", "IP_1", "Benign",
     "Benign melanocytic proliferations", "Nevus", 0),
    ("ISIC_0000002", "MILK study team", "CC-BY-NC", "dermoscopic", "IL_1", "IP_1", "Benign",
     "Benign melanocytic proliferations", "Nevus", 0),
    ("ISIC_0000003", "MILK study team", "CC-BY-NC", "clinical: close-up", "IL_1", "IP_1", "Benign",
     "Benign melanocytic proliferations", "Nevus", 0),
    ("ISIC_0000004", "Hospital Clinic de Barcelona", "CC-BY-NC", "dermoscopic", "IL_2", "IP_2", "Malignant",
     "Malignant epidermal proliferations", "Squamous cell carcinoma, NOS", 0),
    ("ISIC_0000005", "ViDIR Group", "CC-BY-NC", "dermoscopic", "IL_3", "IP_3", "Malignant",
     "Malignant epidermal proliferations", "Squamous cell carcinoma, NOS", 0),
    ("ISIC_0000006", "Memorial Sloan Kettering", "CC-BY", "TBP tile: close-up", "IL_4", "IP_4", "Benign",
     None, None, None),
    ("ISIC_0000007", "Somewhere", "CC-0", "clinical: overview", None, None, None, None, None, None),
]  # fmt: skip


@pytest.fixture
def lake_inputs(spark, tmp_path):
    from pyspark.sql import types as T

    schema = T.StructType(
        [T.StructField(n, T.StringType()) for n in ("isic_id", "attribution", "copyright_license", "image_type",
                                                     "lesion_id", "patient_id", "diagnosis_1", "diagnosis_2",
                                                     "diagnosis_3")]
        + [T.StructField("acquisition_day", T.IntegerType())]
    )  # fmt: skip
    spark.createDataFrame(SNAPSHOT, schema).write.parquet(str(tmp_path / "meta.parquet"))
    lists = tmp_path / "lists"
    lists.mkdir()
    members = {212: ["ISIC_0000001", "ISIC_0000005"], 425: ["ISIC_0000002", "ISIC_0000003"], 424: [],
               249: ["ISIC_0000004", "ISIC_9999999"], 406: [], 390: ["ISIC_0000006"]}  # fmt: skip
    attribution = {r[0]: r[1] for r in SNAPSHOT}
    for cid, ids in members.items():
        with (lists / f"collection_{cid}.csv").open("w", newline="") as handle:
            w = csv.writer(handle)
            w.writerow(["isic_id", "attribution", "copyright_license"])
            for i in ids:
                w.writerow([i, "MILK study team" if cid == 212 else attribution.get(i, "x"), "CC-BY-NC"])
    return str(tmp_path / "meta.parquet"), str(lists)


@pytest.fixture
def bronze(spark, lake_inputs):
    import bronze_sources
    from pyspark.sql import functions as F
    from sources import registry

    rows, checks = bronze_sources.build(spark, registry.runnable(registry.load()), *lake_inputs, None)
    return rows.withColumn("event_timestamp", F.lit(datetime(2026, 1, 1))), checks


def test_modality_column_matches_the_host_rule(spark):
    from sources import common, isic

    values = ["dermoscopic", "clinical: close-up", "clinical: overview", "TBP tile: close-up", "RCM: tile", "", None]
    frame = spark.createDataFrame([(v,) for v in values], "image_type string")
    got = [r.m for r in frame.select(isic.modality_column().alias("m")).collect()]
    assert got == [common.modality(v) for v in values]


def test_the_adapters_cover_every_snapshot_row_once_or_more_and_report_mismatches(bronze):
    import bronze_sources

    rows, checks = bronze
    assert checks["snapshot_rows"] == 7 and checks["distinct_isic_ids"] == 7
    assert bronze_sources.problems(checks) == []
    per = checks["sources"]
    assert per["ham10000"]["rows"] == 2 and per["milk10k"]["rows"] == 2
    assert per["bcn20000"]["list_rows_not_in_snapshot"] == 1  # ISIC_9999999 is listed but not in the snapshot
    assert per["ham10000"]["attribution_differs_from_list"] == 2  # list says MILK study team, snapshot ViDIR
    assert per["ham10000"]["rows_minus_published"] == 2 - 10015
    assert per["isic_other"]["rows"] == 1 and per["isic_other"]["list_rows"] is None
    other = rows.filter("dataset = 'isic_other'").first()
    assert other.isic_id == "ISIC_0000007" and other.adapter == "isic_rest" and other.modality == "clinical"
    assert rows.filter("dataset = 'isic2024'").first().modality == "tbp_tile"
    assert rows.first().original_metadata["isic_id"] == rows.first().isic_id


def test_silver_keeps_one_row_per_image_and_the_dataset_override_wins(spark, bronze):
    import silver_sources
    from sources import registry, taxonomy

    rows, _ = bronze
    order = [s.dataset for s in registry.runnable(registry.load())]
    images = silver_sources.apply_map(silver_sources.canonical(rows, order),
                                      silver_sources.map_frame(spark, taxonomy.load()))  # fmt: skip
    assert images.count() == 7
    by_id = {r.isic_id: r for r in images.collect()}
    assert by_id["ISIC_0000005"].shared_class == "AKIEC" and by_id["ISIC_0000005"].map_scope == "ham10000"
    assert by_id["ISIC_0000004"].shared_class == "SCCKA" and by_id["ISIC_0000004"].map_scope == "*"
    assert by_id["ISIC_0000006"].label_level == 1 and by_id["ISIC_0000006"].shared_class is None
    assert by_id["ISIC_0000007"].label_level == 0
    assert all(r.label_level is not None for r in by_id.values())


def test_an_unmapped_path_leaves_label_level_null(spark, bronze):
    import silver_sources
    from sources import taxonomy

    rows, _ = bronze
    mapping = [r for r in taxonomy.load() if r["diagnosis_3"] != "Nevus"]
    images = silver_sources.apply_map(silver_sources.canonical(rows, ["ham10000", "milk10k"]),
                                      silver_sources.map_frame(spark, mapping))  # fmt: skip
    assert images.filter("label_level IS NULL").count() == 3


def test_pairs_and_the_lesion_overlap(spark, bronze):
    import silver_sources
    from sources import registry, taxonomy

    rows, _ = bronze
    order = [s.dataset for s in registry.runnable(registry.load())]
    images = silver_sources.apply_map(silver_sources.canonical(rows, order),
                                      silver_sources.map_frame(spark, taxonomy.load()))  # fmt: skip
    pairs = silver_sources.pairs(images).collect()
    assert len(pairs) == 1 and pairs[0].clinical_isic_id == "ISIC_0000003"
    # IL_1 has a HAM10000 and a MILK10k dermoscopic image: the MILK10k clinical image pairs with its own source's
    assert pairs[0].dermoscopic_isic_id == "ISIC_0000002" and pairs[0].dataset == "milk10k"
    assert pairs[0].pair_rule == "one_each" and pairs[0].day_gap == 0
    overlap = silver_sources.overlap(images).collect()
    assert [(r.lesion_id, r.datasets, r.images) for r in overlap] == [("IL_1", ["ham10000", "milk10k"], 3)]
    assert overlap[0].split_group == "lesion:IL_1"


def test_dedup_finds_each_level_and_banding_keeps_close_pairs(spark, bronze):
    import silver_sources
    import source_dedup
    from sources import registry, taxonomy

    rows, _ = bronze
    order = [s.dataset for s in registry.runnable(registry.load())]
    images = silver_sources.apply_map(silver_sources.canonical(rows, order),
                                      silver_sources.map_frame(spark, taxonomy.load()))  # fmt: skip
    a = "0123456789abcdef"
    near = "0123456789abcdee"  # one bit from a
    far = "fedcba9876543210"
    stats = spark.createDataFrame(
        [("ISIC_0000001", "lake_object", "s1", a), ("ISIC_0000002", "milk10k_folder", "s2", near),
         ("ISIC_0000003", "milk10k_folder", "s3", a), ("ISIC_0000004", "lake_object", "s1", far),
         ("ISIC_0000005", "lake_object", "s5", far)],
        "isic_id string, image_origin string, sha256 string, dhash string",
    )  # fmt: skip
    listed = spark.createDataFrame(
        [("ham10000", "ISIC_0000002", "ham10000:ISIC_0000002"), ("milk10k", "ISIC_0000002", "milk10k:ISIC_0000002")],
        "dataset string, isic_id string, image_key string",
    )
    pairs, _, info = source_dedup.find(images, stats, listed, bands=8, max_distance=7, max_bucket=10)
    got = {(r.level, r.isic_id_a, r.isic_id_b, r.distance) for r in pairs.collect()}
    assert ("isic_id", "ISIC_0000002", "ISIC_0000002", None) in got
    assert ("sha256", "ISIC_0000001", "ISIC_0000004", 0) in got
    assert ("dhash", "ISIC_0000001", "ISIC_0000002", 1) in got
    assert ("dhash", "ISIC_0000004", "ISIC_0000005", 0) in got
    assert not any(r[0] == "dhash" and "ISIC_0000003" in r[1:3] for r in got)  # clinical: compared within its modality
    assert info["skipped_buckets"]["buckets"] == 0
    assert info["close_pairs"] == sum(r[0] == "dhash" for r in got)
    assert info["band_comparisons"] >= info["close_pairs"]


def test_dedup_filters_the_distance_inside_the_join(spark, bronze):
    import silver_sources
    import source_dedup
    from sources import registry, taxonomy

    rows, _ = bronze
    order = [s.dataset for s in registry.runnable(registry.load())]
    images = silver_sources.apply_map(silver_sources.canonical(rows, order),
                                      silver_sources.map_frame(spark, taxonomy.load()))  # fmt: skip
    # ISIC_0000001 and ISIC_0000004 share the first band only and differ in 12 bits: compared, not kept
    stats = spark.createDataFrame(
        [("ISIC_0000001", "lake_object", "s1", "0123456789abcdef"),
         ("ISIC_0000004", "lake_object", "s4", "0123fffffffffff0")],
        "isic_id string, image_origin string, sha256 string, dhash string",
    )  # fmt: skip
    listed = spark.createDataFrame([], "dataset string, isic_id string, image_key string")
    pairs, _, info = source_dedup.find(images, stats, listed, bands=4, max_distance=3, max_bucket=10)
    assert [r for r in pairs.collect() if r.level == "dhash"] == []
    assert (info["band_comparisons"], info["close_pairs"], info["largest_bucket"]) == (1, 0, 2)


def test_dup_sample_draws_close_pairs_with_objects_and_writes_blind_files(spark, tmp_path):
    import csv as csv_module

    import source_dup_sample
    from PIL import Image

    uris = {}
    for i, colour in enumerate(["red", "blue", "green"], start=1):
        path = tmp_path / f"ISIC_000000{i}.jpg"
        Image.new("RGB", (60, 40), colour).save(path)
        uris[f"ISIC_000000{i}"] = f"file://{path}"
    images = spark.createDataFrame(
        [("ISIC_0000001", uris["ISIC_0000001"], "IL_1", "dermoscopic"),
         ("ISIC_0000002", uris["ISIC_0000002"], "IL_1", "dermoscopic"),
         ("ISIC_0000003", uris["ISIC_0000003"], "IL_2", "dermoscopic"),
         ("ISIC_0000004", None, "IL_3", "dermoscopic")],
        "isic_id string, object_uri string, lesion_id string, modality string",
    )  # fmt: skip
    duplicates = spark.createDataFrame(
        [("dhash", "ISIC_0000001", "ISIC_0000002", "ham10000", "milk10k", 1),
         ("dhash", "ISIC_0000001", "ISIC_0000003", "ham10000", "ham10000", 3),
         ("dhash", "ISIC_0000002", "ISIC_0000003", "milk10k", "ham10000", 5),
         ("dhash", "ISIC_0000003", "ISIC_0000004", "ham10000", "isic2024", 0),
         ("sha256", "ISIC_0000001", "ISIC_0000003", "ham10000", "ham10000", 0)],
        "level string, isic_id_a string, isic_id_b string, dataset_a string, dataset_b string, distance int",
    )  # fmt: skip
    rows = source_dup_sample.sample(duplicates, images, count=10, seed=30, max_distance=3)
    assert {(r.isic_id_a, r.isic_id_b) for r in rows} == {("ISIC_0000001", "ISIC_0000002"),
                                                           ("ISIC_0000001", "ISIC_0000003")}  # fmt: skip
    assert rows == source_dup_sample.sample(duplicates, images, count=10, seed=30, max_distance=3)
    cross = source_dup_sample.sample(duplicates, images, count=10, seed=30, max_distance=3, cross_source=True)
    assert {(r.isic_id_a, r.isic_id_b) for r in cross} == {("ISIC_0000001", "ISIC_0000002")}

    image = source_dup_sample.side_by_side(Path(uris["ISIC_0000001"][7:]).read_bytes(),
                                           Path(uris["ISIC_0000002"][7:]).read_bytes(), "pair 01", side=64)  # fmt: skip
    assert Image.open(io.BytesIO(image)).size == (2 * 64 + 3 * source_dup_sample.GAP,
                                                  64 + source_dup_sample.HEADER + source_dup_sample.GAP)  # fmt: skip
    out = tmp_path / "out"
    source_dup_sample.put(str(out), "pairs.csv", source_dup_sample.csv_text(
        source_dup_sample.PAIR_COLUMNS, [{"pair": 1, "label": ""}]).encode(), "text/csv")  # fmt: skip
    header = next(csv_module.reader((out / "pairs.csv").open()))
    assert header == source_dup_sample.PAIR_COLUMNS and "same_lesion" not in header


def test_hamming_column_matches_the_host_rule(spark):
    import source_dedup
    from pyspark.sql import functions as F
    from sources import common

    values = [("0" * 16, "f" * 16), ("0123456789abcdef", "0123456789abcdee"), ("8000000000000000", "0" * 16)]
    frame = spark.createDataFrame(values, "a string, b string")
    got = [r.d for r in frame.select(source_dedup.hamming(F.col("a"), F.col("b")).alias("d")).collect()]
    assert got == [common.hamming(a, b) for a, b in values]


def test_hash_partition_checks_sha256_and_hashes_from_the_reduced_decode(spark, tmp_path):
    import hashlib

    import image_stats
    import source_image_hashes
    from PIL import Image

    jobs = Path(source_image_hashes.__file__).parent
    for module in ("image_stats.py", "source_image_stats.py", "source_image_hashes.py"):  # for the Python workers
        spark.sparkContext.addPyFile(str(jobs / module))
    rows = []
    for i, colour in enumerate(["red", "navy"], start=1):
        path = tmp_path / f"ISIC_000000{i}.jpg"
        Image.new("RGB", (640, 480), colour).save(path)
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        rows.append((f"ISIC_000000{i}", "lake_object", f"file://{path}", digest, i % 2))
    todo = spark.createDataFrame(
        rows, "isic_id string, image_origin string, uri string, expected_sha256 string, chunk int"
    )
    schema = "isic_id string, image_origin string, chunk int, sha256 string, file_bytes long, " + ", ".join(
        f"{n} {k}" for n, k in source_image_hashes.HASH_COLUMNS
    )
    got = {r.isic_id: r for r in todo.mapInPandas(source_image_hashes.hash_partition, schema).collect()}
    assert got["ISIC_0000001"].sha256 == rows[0][3] and got["ISIC_0000002"].chunk == 0
    assert (got["ISIC_0000001"].decoded_width, got["ISIC_0000001"].decoded_height) == (160, 120)
    data = (tmp_path / "ISIC_0000001.jpg").read_bytes()
    assert got["ISIC_0000001"].dhash == image_stats.reduced_dhash(data)["dhash"]
    bad = spark.createDataFrame([(*rows[0][:3], "0" * 64, 1)], todo.schema)
    with pytest.raises(Exception, match="sha256 differs from bronze"):
        bad.mapInPandas(source_image_hashes.hash_partition, schema).collect()


def test_hashes_plan_is_recomputed_from_pinned_snapshots_without_a_checkpoint(spark):
    import source_image_hashes

    spark.sql("CREATE NAMESPACE IF NOT EXISTS lake.hplan")
    spark.sql("CREATE TABLE lake.hplan.images (isic_id string, object_uri string, sha256 string) USING iceberg")
    spark.sql(
        "INSERT INTO lake.hplan.images VALUES ('ISIC_0000001', 'gs://b/1.jpg', 'a'),"
        " ('ISIC_0000002', 'gs://b/2.jpg', 'b'), ('ISIC_0000003', 'gs://b/3.jpg', 'c'), ('ISIC_0000004', NULL, NULL)"
    )
    table = "lake.hplan.source_image_hashes"
    spark.sql(source_image_hashes.ddl(table))

    def hashed(isic_id, version):
        spark.sql(
            f"INSERT INTO {table} VALUES ('{isic_id}', 'lake_object', 0, 's', 1, 1, 1, 1, 1, 'd', {version}, "
            "TIMESTAMP '2026-01-01 00:00:00', TIMESTAMP '2026-01-01 00:00:00', 'r', 'h')"
        )

    _, todo, _, snaps = source_image_hashes.plan(spark, "lake.hplan.images", table, None, 4)
    assert snaps["hashes"] is None and sorted(r.isic_id for r in todo.collect()) == [
        "ISIC_0000001",
        "ISIC_0000002",
        "ISIC_0000003",
    ]
    hashed("ISIC_0000001", source_image_hashes.HASH_VERSION)
    hashed("ISIC_0000002", source_image_hashes.HASH_VERSION - 1)  # an older version is hashed again
    wanted, todo, _, snaps = source_image_hashes.plan(spark, "lake.hplan.images", table, None, 4)
    first = sorted(r.isic_id for r in todo.collect())
    assert first == ["ISIC_0000002", "ISIC_0000003"] and wanted.count() == 3
    hashed("ISIC_0000003", source_image_hashes.HASH_VERSION)  # a commit after the plan was made
    spark.sql("INSERT INTO lake.hplan.images VALUES ('ISIC_0000005', 'gs://b/5.jpg', 'e')")
    assert sorted(r.isic_id for r in todo.collect()) == first  # same rows when recomputed: pinned snapshots
    plan_text = todo._jdf.queryExecution().optimizedPlan().toString()
    assert "LogicalRDD" not in plan_text and "Checkpoint" not in plan_text  # nothing that a lost executor takes along
    assert {r.chunk for r in todo.collect()} <= {0, 1, 2, 3}


def test_stats_plan_skips_the_current_version_and_reads_pinned_snapshots(spark):
    import source_image_stats
    from image_stats import STATS_VERSION

    spark.sql("CREATE NAMESPACE IF NOT EXISTS lake.splan")
    spark.sql("CREATE TABLE lake.splan.images (isic_id string, object_uri string, sha256 string) USING iceberg")
    spark.sql(
        "INSERT INTO lake.splan.images VALUES ('ISIC_0000001', 'gs://b/1.jpg', 'a'),"
        " ('ISIC_0000002', 'gs://b/2.jpg', 'b')"
    )
    table = "lake.splan.source_image_stats"
    spark.sql(source_image_stats.ddl(table))
    schema = spark.table(table).schema
    from datetime import datetime

    sample = {f.name: None for f in schema.fields}
    day = datetime(2026, 1, 1)
    sample |= {"isic_id": "ISIC_0000001", "image_origin": "lake_object", "sha256": "s", "file_bytes": 1,
               "stats_version": STATS_VERSION, "event_timestamp": day, "ingested_at": day,
               "ingest_run_id": "r", "record_hash": "h"}  # fmt: skip
    spark.createDataFrame([sample], schema).writeTo(table).append()
    wanted, todo, _, snaps = source_image_stats.plan(spark, "lake.splan.images", table, None, 8)
    assert [r.isic_id for r in todo.collect()] == ["ISIC_0000002"] and wanted.count() == 2
    spark.sql("INSERT INTO lake.splan.images VALUES ('ISIC_0000003', 'gs://b/3.jpg', 'c')")
    assert [r.isic_id for r in todo.collect()] == ["ISIC_0000002"]  # pinned: a later commit does not change the plan
    assert snaps["stats"] is not None and {r.chunk for r in wanted.collect()} <= set(range(8))


def test_gold_has_the_new_columns_and_the_export_is_readable_without_the_catalog(spark, bronze, tmp_path):
    import hashlib
    import json

    import gold_export
    import gold_sources
    import pyarrow.parquet as pq
    import silver_sources
    from pyspark.sql import functions as F
    from source_gold_ddl import COLUMNS, ROLES, STATS
    from sources import registry, taxonomy

    rows, _ = bronze
    order = [s.dataset for s in registry.runnable(registry.load())]
    images = silver_sources.apply_map(silver_sources.canonical(rows, order),
                                      silver_sources.map_frame(spark, taxonomy.load()))  # fmt: skip
    ns, gold = "lake.gsilver", "lake.ggold"
    spark.sql(f"CREATE NAMESPACE IF NOT EXISTS {ns}")
    images.writeTo(f"{ns}.source_images").createOrReplace()
    silver_pairs = silver_sources.pairs(images).withColumn("event_timestamp", F.lit(datetime(2026, 1, 1)))
    one = silver_pairs.first().asDict()
    # an isic_other lesion with two pairs (images without statistics): both are rows of the pair table
    derm = "ISIC_0000093"
    extra = [one | {"lesion_id": "IL_9", "dataset": "isic_other", "clinical_isic_id": c, "dermoscopic_isic_id": derm,
                    "clinical_image_key": f"isic_other:{c}", "dermoscopic_image_key": f"isic_other:{derm}"}
             for c in ("ISIC_0000091", "ISIC_0000092")]  # fmt: skip
    all_pairs = silver_pairs.unionByName(spark.createDataFrame(extra, silver_pairs.schema))
    all_pairs.writeTo(f"{ns}.lesion_image_pairs").createOrReplace()
    silver_sources.overlap(images).writeTo(f"{ns}.source_lesion_overlap").createOrReplace()
    ids = [r.isic_id for r in images.select("isic_id").collect() if r.isic_id != "ISIC_0000003"]  # no statistics
    spark.createDataFrame(
        [(i, "lake_object", 1000, 1.25, *[float(k)] * len(STATS)) for k, i in enumerate(ids)],
        "isic_id string, image_origin string, file_bytes bigint, aspect_ratio double, "
        + ", ".join(f"{n} double" for n in STATS),
    ).writeTo(f"{ns}.source_image_stats").createOrReplace()
    spark.createDataFrame(
        [("sha256", "ISIC_0000001", "ISIC_0000005", "ham10000", "ham10000", 0),
         ("dhash", "ISIC_0000001", "ISIC_0000005", "ham10000", "ham10000", 0),
         ("dhash", "ISIC_0000002", "ISIC_0000004", "milk10k", "bcn20000", 1)],
        "level string, isic_id_a string, isic_id_b string, dataset_a string, dataset_b string, distance int",
    ).writeTo(f"{ns}.source_duplicates").createOrReplace()  # fmt: skip
    lists = tmp_path / "ham_splits"
    lists.mkdir()
    (lists / "collection_67.csv").write_text("isic_id,attribution\nISIC_0000005,x\n")
    (lists / "collection_73.csv").write_text("isic_id,attribution\nISIC_0000001,x\n")

    spark.sql(f"CREATE NAMESPACE IF NOT EXISTS {gold}")
    import re

    import source_gold_ddl

    old = re.sub(r",\s*has_stats BOOLEAN", "", source_gold_ddl.ddl(gold, "lesion_pair_features"))
    spark.sql(old)  # a table from before has_stats: gold adds the column
    assert "has_stats" not in spark.table(f"{gold}.lesion_pair_features").columns
    _, builds = gold_sources.write(
        spark, gold_sources.build(spark, ns, str(lists)), gold, datetime(2026, 1, 2), {}, "b1"
    )
    assert builds["lesion_pair_features"] == {"build_id": "b1", "entities": 3, "membership": "appended"}
    labels = {r.isic_id: r for r in spark.table(f"{gold}.source_image_labels").collect()}
    assert labels["ISIC_0000005"].isic2018_split == "test" and labels["ISIC_0000001"].isic2018_split == "validation"
    assert labels["ISIC_0000001"].exact_duplicate and labels["ISIC_0000001"].near_dup_min_distance == 0
    assert not labels["ISIC_0000001"].near_dup_cross_source and labels["ISIC_0000002"].near_dup_cross_source
    assert labels["ISIC_0000003"].near_dup_min_distance is None and labels["ISIC_0000003"].exact_duplicate is False
    assert labels["ISIC_0000004"].diagnosis_3 == "Squamous cell carcinoma, NOS"
    features = {r.isic_id: r for r in spark.table(f"{gold}.source_image_features").collect()}
    assert features["ISIC_0000002"].lesion_id == "IL_1" and "object_uri" in features["ISIC_0000002"].asDict()
    pairs = spark.table(f"{gold}.lesion_pair_features").collect()
    assert len(pairs) == 3 and sorted(p.dataset for p in pairs) == ["isic_other", "isic_other", "milk10k"]
    assert all(p.has_stats is False for p in pairs if p.dataset == "isic_other")
    pair = next(p for p in pairs if p.dataset == "milk10k")  # kept although its clinical image has no statistics
    assert (pair.clinical_isic_id, pair.dermoscopic_isic_id) == ("ISIC_0000003", "ISIC_0000002")
    assert pair.has_stats is False and pair.clinical_luminance_mean is None and pair.delta_sharpness is None
    assert pair.dermoscopic_luminance_mean is not None

    out = tmp_path / "exports"
    first = gold_export.export(spark, gold, f"file://{out}", rows_per_file=3)
    assert first["written"] and gold_export.export(spark, gold, f"file://{out}", 3)["written"] is False
    folder = out / first["version"]
    manifest = json.loads((folder / "manifest.json").read_text())
    for name, table in manifest["tables"].items():
        assert [c["name"] for c in table["schema"]][: len(COLUMNS[name])] == [c.split()[0] for c in COLUMNS[name]]
        assert all(c["role"] in ROLES for c in table["schema"])
        read = 0
        for f in table["files"]:
            data = (folder / f["path"]).read_bytes()
            assert hashlib.sha256(data).hexdigest() == f["sha256"] and len(data) == f["bytes"]
            read += pq.read_table(folder / f["path"]).num_rows
        assert read == table["rows"] == spark.table(f"{gold}.{name}").count()
        assert table["source_snapshot"]["snapshot_id"]
    features = manifest["tables"]["source_image_features"]
    assert len(features["files"]) == 3  # 7 rows, 3 per file
    assert features["non_null_by_dataset"]["milk10k"]["fitzpatrick_skin_type"] == 0
    pair_counts = manifest["tables"]["lesion_pair_features"]["non_null_by_dataset"]["milk10k"]
    assert (
        pair_counts["lesion_id"] == 1 and pair_counts["has_stats"] == 1 and pair_counts["clinical_luminance_mean"] == 0
    )
    gap = manifest["tables"]["lesion_pair_features"]["missing_by_dataset"]["milk10k"]
    assert gap["clinical_luminance_mean"] == 1 and "dermoscopic_luminance_mean" not in gap and "lesion_id" not in gap
    pair_table = manifest["tables"]["lesion_pair_features"]
    assert pair_table["rows_by_dataset"] == {"isic_other": 2, "milk10k": 1}
    assert pair_table["entity_keys"] == ["lesion_id", "clinical_isic_id"]
    assert pair_table["build"]["build_id"] == "b1" and pair_table["build"]["latest_rows_not_in_build"] == 0
    assert manifest["build_snapshot"]["snapshot_id"]
    roles = {c["name"]: c["role"] for c in features["schema"]}
    assert roles["lesion_id"] == "key" and roles["dataset"] == roles["dark_border_ratio"] == "not_a_feature"

    # a later build where one pair left silver: gold keeps its history, the export leaves it out
    all_pairs.filter(F.col("clinical_isic_id") != "ISIC_0000092").writeTo(f"{ns}.lesion_image_pairs").createOrReplace()
    _, builds = gold_sources.write(
        spark, gold_sources.build(spark, ns, str(lists)), gold, datetime(2026, 1, 3), {}, "b2"
    )
    assert (
        builds["lesion_pair_features"]["membership"] == "appended" and builds["lesion_pair_features"]["entities"] == 2
    )
    assert builds["source_image_features"]["membership"] == "unchanged"  # same images: b1 stays their build
    gone = spark.table(f"{gold}.lesion_pair_features").filter(F.col("clinical_isic_id") == "ISIC_0000092").count()
    assert gone == 1  # history unchanged
    second = gold_export.export(spark, gold, f"file://{out}", rows_per_file=3)
    assert second["written"] and second["version"] != first["version"]
    manifest2 = json.loads((out / second["version"] / "manifest.json").read_text())
    pair_table = manifest2["tables"]["lesion_pair_features"]
    assert pair_table["rows"] == 2 and pair_table["rows_by_dataset"] == {"isic_other": 1, "milk10k": 1}
    assert pair_table["build"]["build_id"] == "b2" and pair_table["build"]["latest_rows_not_in_build"] == 1
    assert manifest2["tables"]["source_image_features"]["build"]["build_id"] == "b1"
    exported = pq.read_table(out / second["version"] / pair_table["files"][0]["path"]).column("clinical_isic_id")
    assert "ISIC_0000092" not in exported.to_pylist()
    # the same silver again: nothing appended, the same export version
    _, builds = gold_sources.write(
        spark, gold_sources.build(spark, ns, str(lists)), gold, datetime(2026, 1, 4), {}, "b3"
    )
    assert {b["membership"] for b in builds.values()} == {"unchanged"}
    assert gold_export.export(spark, gold, f"file://{out}", 3) == {"version": second["version"], "uri": second["uri"],
                                                                   "written": False}  # fmt: skip
