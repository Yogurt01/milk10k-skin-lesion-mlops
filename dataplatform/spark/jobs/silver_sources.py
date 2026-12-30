"""Silver of the multi-source bronze: one row per image, the shared taxonomy, clinical-dermoscopic pairs and the
cross-source lesion overlap (docs/multi-source-design.md, sections 5-7).

Tables in <namespace> (default lake.silver):
    source_images          one row per ISIC image (581,002 for the full snapshot). primary_dataset is the first of
                           its sources in registry order; `datasets` lists all of them. Diagnosis mapped with
                           reference/taxonomy_map.csv (version 2): shared_class, label_level, malignant.
    lesion_image_pairs     each clinical image with one dermoscopic image of the same lesion: pair_rule one_each
                           when the lesion has exactly one of each, nearest_day otherwise (closest acquisition_day,
                           then the lowest isic_id)
    source_lesion_overlap  lesions whose images have more than one primary dataset (MILK10k and HAM10000 share
                           lesion ids): the groups that later training splits must keep together

Gate: the job writes nothing and exits 1 if the map breaks a rule (sources/taxonomy.py) or if any image's
diagnosis path has no map row. With --milk10k-labels (the main project's train_metadata.csv, read-only) it also
counts how often the map agrees with MILK10k's own class of each lesion.

Usage (job image): spark-submit silver_sources.py [--bronze lake.bronze.source_images] [--namespace lake.silver]
    [--milk10k-labels /milk10k/train_metadata.csv]
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import uuid
from datetime import UTC, datetime
from pathlib import Path

from catalog_session import catalog_session
from lake_merge import conform, lineage, record_hash, upsert
from pyspark.sql import DataFrame, SparkSession, Window
from pyspark.sql import functions as F
from sources import registry, taxonomy

PROPS = "TBLPROPERTIES ('format-version' = '2', 'write.parquet.compression-codec' = 'zstd')"
LINEAGE = (
    "event_timestamp TIMESTAMP NOT NULL, ingested_at TIMESTAMP NOT NULL, ingest_run_id STRING NOT NULL, "
    "record_hash STRING NOT NULL"
)
META = {  # original_metadata key -> (column, type)
    "diagnosis_1": "string",
    "diagnosis_2": "string",
    "diagnosis_3": "string",
    "age_approx": "double",
    "sex": "string",
    "anatom_site_1": "string",
    "fitzpatrick_skin_type": "string",
    "tbp_tile_type": "string",
    "dermoscopic_type": "string",
    "acquisition_day": "double",
    "image_manipulation": "string",
    "diagnosis_confirm_type": "string",
}


def ddl(namespace: str) -> dict[str, str]:
    return {
        "source_images": f"""CREATE TABLE IF NOT EXISTS {namespace}.source_images (
    image_key STRING NOT NULL COMMENT '<primary_dataset>:<isic_id>',
    isic_id STRING NOT NULL, primary_dataset STRING NOT NULL,
    datasets ARRAY<STRING> NOT NULL COMMENT 'every source that lists the image, in registry order',
    lesion_id STRING, patient_id STRING, licence STRING NOT NULL, attribution STRING NOT NULL,
    modality STRING NOT NULL, image_type STRING,
    diagnosis_1 STRING, diagnosis_2 STRING, diagnosis_3 STRING,
    shared_class STRING COMMENT 'one of the 11 MILK10k classes, NULL below label_level 3',
    label_level INT NOT NULL COMMENT '3 class known, 1 only diagnosis_1, 0 no diagnosis',
    malignant BOOLEAN, map_version STRING NOT NULL, map_scope STRING NOT NULL,
    age_approx INT, sex STRING, anatom_site_1 STRING, fitzpatrick_skin_type STRING, tbp_tile_type STRING,
    dermoscopic_type STRING, acquisition_day INT, image_manipulation STRING, diagnosis_confirm_type STRING,
    object_uri STRING, sha256 STRING,
    {LINEAGE}
) USING iceberg PARTITIONED BY (primary_dataset)
COMMENT 'Silver: one row per image across sources, diagnosis in the shared taxonomy (map version 2)' {PROPS}""",
        "lesion_image_pairs": f"""CREATE TABLE IF NOT EXISTS {namespace}.lesion_image_pairs (
    lesion_id STRING NOT NULL, dataset STRING NOT NULL COMMENT 'primary dataset of the clinical image',
    clinical_image_key STRING NOT NULL, dermoscopic_image_key STRING NOT NULL,
    clinical_isic_id STRING NOT NULL, dermoscopic_isic_id STRING NOT NULL,
    pair_rule STRING NOT NULL COMMENT 'one_each or nearest_day', day_gap INT,
    {LINEAGE}
) USING iceberg COMMENT 'Silver: clinical-dermoscopic image pairs of one lesion' {PROPS}""",
        "source_lesion_overlap": f"""CREATE TABLE IF NOT EXISTS {namespace}.source_lesion_overlap (
    lesion_id STRING NOT NULL, datasets ARRAY<STRING> NOT NULL COMMENT 'primary datasets of its images',
    images INT NOT NULL, images_per_dataset MAP<STRING, INT> NOT NULL,
    split_group STRING NOT NULL COMMENT 'keep these images in one split',
    {LINEAGE}
) USING iceberg COMMENT 'Silver: lesions whose images come from more than one source' {PROPS}""",
    }


def canonical(bronze: DataFrame, order: list[str]) -> DataFrame:
    """One row per isic_id: the row of its first source in registry order, plus the list of its sources."""
    rank = F.array_position(F.array(*[F.lit(d) for d in order]), F.col("dataset"))
    ranked = bronze.withColumn("_rank", rank)
    datasets = ranked.groupBy("isic_id").agg(
        F.transform(F.array_sort(F.collect_list(F.struct("_rank", "dataset"))), lambda x: x["dataset"]).alias(
            "datasets"
        )
    )
    first = ranked.withColumn("_n", F.row_number().over(Window.partitionBy("isic_id").orderBy("_rank"))).filter(
        "_n = 1"
    )
    meta = {name: F.col("original_metadata")[name].cast(kind) for name, kind in META.items()}
    return first.join(datasets, "isic_id").select(
        F.concat(F.col("dataset"), F.lit(":"), F.col("isic_id")).alias("image_key"),
        "isic_id",
        F.col("dataset").alias("primary_dataset"),
        "datasets",
        "lesion_id",
        "patient_id",
        "licence",
        "attribution",
        "modality",
        F.col("image_type_original").alias("image_type"),
        *[meta[n].alias(n) for n in ("diagnosis_1", "diagnosis_2", "diagnosis_3")],
        meta["age_approx"].cast("int").alias("age_approx"),
        *[
            meta[n].alias(n)
            for n in ("sex", "anatom_site_1", "fitzpatrick_skin_type", "tbp_tile_type", "dermoscopic_type")
        ],
        meta["acquisition_day"].cast("int").alias("acquisition_day"),
        meta["image_manipulation"].alias("image_manipulation"),
        meta["diagnosis_confirm_type"].alias("diagnosis_confirm_type"),
        "object_uri",
        "sha256",
        "event_timestamp",
    )


def map_frame(spark: SparkSession, rows: list[dict[str, str]]) -> DataFrame:
    return spark.createDataFrame(
        [
            (
                r["scope"],
                r["diagnosis_1"],
                r["diagnosis_2"],
                r["diagnosis_3"],
                r["shared_class"] or None,
                int(r["label_level"]),
                {"true": True, "false": False}.get(r["malignant"]),
            )
            for r in rows
        ],
        "m_scope string, m_d1 string, m_d2 string, m_d3 string, shared_class string, label_level int, "
        "malignant boolean",
    )


def apply_map(images: DataFrame, mapping: DataFrame) -> DataFrame:
    """Dataset row first, then the * row; an unmapped path keeps label_level NULL (the gate counts those)."""
    keyed = images.withColumns({f"_k{i}": F.coalesce(F.col(f"diagnosis_{i}"), F.lit("")) for i in (1, 2, 3)})
    specific = mapping.filter("m_scope != '*'")
    generic = mapping.filter("m_scope = '*'")
    s = specific.select([F.col(c).alias("s_" + c) for c in specific.columns])
    g = generic.select([F.col(c).alias("g_" + c) for c in generic.columns])
    joined = keyed.join(
        s,
        (keyed["primary_dataset"] == s["s_m_scope"])
        & (keyed["_k1"] == s["s_m_d1"])
        & (keyed["_k2"] == s["s_m_d2"])
        & (keyed["_k3"] == s["s_m_d3"]),
        "left",
    ).join(g, (keyed["_k1"] == g["g_m_d1"]) & (keyed["_k2"] == g["g_m_d2"]) & (keyed["_k3"] == g["g_m_d3"]), "left")
    use_s = F.col("s_m_scope").isNotNull()
    return joined.select(
        *images.columns,
        F.when(use_s, F.col("s_shared_class")).otherwise(F.col("g_shared_class")).alias("shared_class"),
        F.when(use_s, F.col("s_label_level")).otherwise(F.col("g_label_level")).alias("label_level"),
        F.when(use_s, F.col("s_malignant")).otherwise(F.col("g_malignant")).alias("malignant"),
        F.lit(taxonomy.MAP_VERSION).alias("map_version"),
        F.when(use_s, F.col("s_m_scope")).otherwise(F.lit("*")).alias("map_scope"),
    )


def pairs(images: DataFrame) -> DataFrame:
    """Clinical-dermoscopic pairs of a lesion within one source: a lesion shared with another source (MILK10k and
    HAM10000) is paired with its own source's images only, never across sources."""
    with_lesion = images.filter(F.col("lesion_id").isNotNull()).withColumn("dataset", F.col("primary_dataset"))
    clinical = with_lesion.filter("modality = 'clinical'").select(
        "lesion_id",
        F.col("primary_dataset").alias("dataset"),
        F.col("image_key").alias("clinical_image_key"),
        F.col("isic_id").alias("clinical_isic_id"),
        F.col("acquisition_day").alias("c_day"),
    )
    derm = with_lesion.filter("modality = 'dermoscopic'").select(
        "lesion_id",
        "dataset",
        F.col("image_key").alias("dermoscopic_image_key"),
        F.col("isic_id").alias("dermoscopic_isic_id"),
        F.col("acquisition_day").alias("d_day"),
    )
    counts = with_lesion.groupBy("lesion_id", "dataset").agg(
        F.sum(F.when(F.col("modality") == "clinical", 1).otherwise(0)).alias("n_c"),
        F.sum(F.when(F.col("modality") == "dermoscopic", 1).otherwise(0)).alias("n_d"),
    )
    gap = F.abs(F.col("c_day") - F.col("d_day"))
    best = Window.partitionBy("clinical_image_key").orderBy(F.coalesce(gap, F.lit(1 << 30)), "dermoscopic_isic_id")
    return (
        clinical.join(derm, ["lesion_id", "dataset"])
        .join(counts, ["lesion_id", "dataset"])
        .withColumn("_n", F.row_number().over(best))
        .filter("_n = 1")
        .select(
            "lesion_id",
            "dataset",
            "clinical_image_key",
            "dermoscopic_image_key",
            "clinical_isic_id",
            "dermoscopic_isic_id",
            F.when((F.col("n_c") == 1) & (F.col("n_d") == 1), "one_each").otherwise("nearest_day").alias("pair_rule"),
            gap.cast("int").alias("day_gap"),
        )
    )


def overlap(images: DataFrame) -> DataFrame:
    per = images.filter(F.col("lesion_id").isNotNull()).groupBy("lesion_id", "primary_dataset").count()
    return (
        per.groupBy("lesion_id")
        .agg(
            F.array_sort(F.collect_list("primary_dataset")).alias("datasets"),
            F.sum("count").cast("int").alias("images"),
            F.map_from_entries(F.collect_list(F.struct("primary_dataset", F.col("count").cast("int")))).alias(
                "images_per_dataset"
            ),
        )
        .filter(F.size("datasets") > 1)
        .withColumn("split_group", F.concat(F.lit("lesion:"), F.col("lesion_id")))
    )


def milk10k_agreement(spark: SparkSession, images: DataFrame, labels: str) -> dict:
    gt = spark.read.option("header", True).csv(labels).select("lesion_id", "diagnostic_class_11").dropDuplicates()
    milk = images.filter("primary_dataset = 'milk10k'").join(gt, "lesion_id")
    rows = milk.groupBy("shared_class", "diagnostic_class_11").count().collect()
    agree = sum(r["count"] for r in rows if r.shared_class == r.diagnostic_class_11)
    return {
        "images_compared": sum(r["count"] for r in rows),
        "agree": agree,
        "disagree": [
            {"map": r.shared_class, "milk10k": r.diagnostic_class_11, "images": r["count"]}
            for r in rows
            if r.shared_class != r.diagnostic_class_11
        ],
    }


def with_lineage(frame: DataFrame, run_id: str, run_at: datetime) -> DataFrame:
    content = list(frame.columns)
    return frame.withColumns({"ingested_at": F.lit(run_at), "ingest_run_id": F.lit(run_id)}).withColumn(
        "record_hash", record_hash(content)
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--bronze", default="lake.bronze.source_images")
    parser.add_argument("--namespace", default="lake.silver")
    parser.add_argument("--milk10k-labels", default="", help="the main project's MILK10k train_metadata.csv")
    parser.add_argument("--reports", type=Path, default=Path("/reports"))
    parser.add_argument("--map", type=Path, default=None, help="another taxonomy map file (the gate check)")
    args = parser.parse_args()
    if not re.fullmatch(r"(lake|lakegcs)\.[a-z][a-z0-9_]*", args.namespace):
        raise SystemExit(f"--namespace must look like lake.<name> or lakegcs.<name>, got {args.namespace!r}")
    map_rows = taxonomy.load(args.map) if args.map else taxonomy.load()
    issues = taxonomy.problems(map_rows)
    if issues:
        print("reference/taxonomy_map.csv: " + "; ".join(issues), file=sys.stderr)
        return 1
    order = [s.dataset for s in registry.runnable(registry.load())]
    run_id, run_at = str(uuid.uuid4()), datetime.now(UTC).replace(microsecond=0)
    spark = catalog_session("silver-sources", [args.namespace, args.bronze])
    try:
        bronze = spark.table(args.bronze)
        images = apply_map(canonical(bronze, order), map_frame(spark, map_rows)).cache()
        unmapped = images.filter(F.col("label_level").isNull())
        n_unmapped = unmapped.count()
        if n_unmapped:
            paths = [
                list(r)
                for r in unmapped.groupBy("diagnosis_1", "diagnosis_2", "diagnosis_3")
                .count()
                .orderBy(F.desc("count"))
                .limit(20)
                .collect()
            ]
            print(
                json.dumps({"gate": "failed", "unmapped_images": n_unmapped, "paths": paths}, indent=2), file=sys.stderr
            )
            return 1
        event = images.select(F.max("event_timestamp")).first()[0]
        frames = {
            "source_images": images,
            "lesion_image_pairs": pairs(images).withColumn("event_timestamp", F.lit(event)),
            "source_lesion_overlap": overlap(images).withColumn("event_timestamp", F.lit(event)),
        }
        keys = {
            "source_images": ["isic_id"],
            "lesion_image_pairs": ["clinical_image_key"],
            "source_lesion_overlap": ["lesion_id"],
        }
        spark.sql(f"CREATE NAMESPACE IF NOT EXISTS {args.namespace}")
        results = {}
        source_tables = lineage(spark, [args.bronze])
        for name, statement in ddl(args.namespace).items():
            spark.sql(statement)
            table = f"{args.namespace}.{name}"
            frame = with_lineage(frames[name], run_id, run_at)
            props = {"source-tables": source_tables, "job": "silver-sources", "ingest-run-id": run_id}
            results[name] = upsert(
                spark, table, conform(spark, frame, table), keys[name], run_id, delete_missing=True, properties=props
            )
        counts = summary(
            images,
            spark.table(f"{args.namespace}.lesion_image_pairs"),
            spark.table(f"{args.namespace}.source_lesion_overlap"),
        )
        if args.milk10k_labels:
            counts["milk10k_label_agreement"] = milk10k_agreement(spark, images, args.milk10k_labels)
        report = {
            "job": "silver-sources",
            "run_id": run_id,
            "run_at": run_at.isoformat(),
            "gate": "passed",
            "map_version": taxonomy.MAP_VERSION,
            "counts": counts,
            "tables": results,
        }
        text = json.dumps(report, indent=2, default=str)
        print(text)
        if args.reports.is_dir():
            for sub, name in (
                ("runs", f"silver-sources-{run_at:%Y%m%dT%H%M%SZ}.json"),
                ("sources", "silver-counts.json"),
            ):
                (args.reports / sub).mkdir(exist_ok=True)
                (args.reports / sub / name).write_text(text + "\n")
        return 0
    finally:
        spark.stop()


def summary(images: DataFrame, pair_table: DataFrame, overlap_table: DataFrame) -> dict:
    by_primary = {r.primary_dataset: r["count"] for r in images.groupBy("primary_dataset").count().collect()}
    multi = images.filter(F.size("datasets") > 1)
    combos = {"+".join(r.datasets): r["count"] for r in multi.groupBy("datasets").count().collect()}
    overlap_by = {"+".join(r.datasets): r["count"] for r in overlap_table.groupBy("datasets").count().collect()}
    return {
        "images": images.count(),
        "images_per_primary_dataset": by_primary,
        "images_in_several_sources": multi.count(),
        "images_in_several_sources_by_combination": combos,
        "label_level": {str(r.label_level): r["count"] for r in images.groupBy("label_level").count().collect()},
        "pairs": {
            f"{r.dataset}/{r.pair_rule}": r["count"]
            for r in pair_table.groupBy("dataset", "pair_rule").count().collect()
        },
        "overlap_lesions": overlap_table.count(),
        "overlap_lesions_by_datasets": overlap_by,
        "overlap_images": overlap_table.agg(F.sum("images")).first()[0],
    }


if __name__ == "__main__":
    sys.exit(main())
