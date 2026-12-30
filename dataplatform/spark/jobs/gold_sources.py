"""Gold of the multi-source silver, and one data card per source (docs/multi-source-design.md, section 8).

Tables in <namespace> (default lake.gold), versioned and insert-only like gold.py (append_versions):
    source_image_features  entity source_image (image_key): source, modality, licence, patient metadata,
                           Fitzpatrick type where the source has it, ISIC 2024 tile type, image statistics
    source_image_labels    shared class, label level, malignant and the split group (the lesion, so images of a
                           lesion shared by two sources stay in one split); not a feature table
    lesion_pair_features   entity lesion (lesion_id): the clinical and the dermoscopic image statistics of a
                           lesion's pair and their difference (clinical minus dermoscopic)

Data cards: <reports>/data-cards/<dataset>.json and .md from the tables and the bronze, silver and dedup reports
in <reports>/sources/. Counts only: no rows, no images. Differences to the published counts are listed.

Usage (job image): spark-submit gold_sources.py [--silver lake.silver] [--namespace lake.gold]
"""

from __future__ import annotations

import argparse
import json
import sys
import uuid
from datetime import UTC, datetime
from pathlib import Path

from catalog_session import catalog_session
from lake_merge import append_versions, conform, lineage, record_hash
from pyspark.sql import DataFrame, Window
from pyspark.sql import functions as F
from source_gold_ddl import KEYS, PAIR_STATS, STATS, column_names, ddl
from sources import registry

FITZPATRICK = {"I": 1, "II": 2, "III": 3, "IV": 4, "V": 5, "VI": 6}


def best_stats(stats: DataFrame) -> DataFrame:
    """One statistics row per image: the lake object first, else the MILK10k folder copy."""
    order = F.when(F.col("image_origin") == "lake_object", 0).otherwise(1)
    return (
        stats.withColumn("_n", F.row_number().over(Window.partitionBy("isic_id").orderBy(order)))
        .filter("_n = 1")
        .select("isic_id", "image_origin", "file_bytes", "aspect_ratio", *STATS)
    )


def build(spark, silver: str) -> dict[str, DataFrame]:
    images = spark.table(f"{silver}.source_images")
    stats = best_stats(spark.table(f"{silver}.source_image_stats"))
    shared = spark.table(f"{silver}.source_lesion_overlap").select("lesion_id", F.lit(True).alias("shared"))
    fitz = F.create_map(*[x for k, v in FITZPATRICK.items() for x in (F.lit(k), F.lit(v))])
    joined = images.join(stats, "isic_id", "left").join(shared, "lesion_id", "left")
    features = joined.select(
        "image_key",
        "isic_id",
        F.col("primary_dataset").alias("dataset"),
        "modality",
        "licence",
        "age_approx",
        "sex",
        "anatom_site_1",
        fitz[F.col("fitzpatrick_skin_type")].cast("int").alias("fitzpatrick_skin_type"),
        "tbp_tile_type",
        "dermoscopic_type",
        F.size("datasets").alias("n_sources"),
        F.coalesce(F.col("shared"), F.lit(False)).alias("on_shared_lesion"),
        F.col("image_origin").isNotNull().alias("has_image_stats"),
        "file_bytes",
        "aspect_ratio",
        *STATS,
        "event_timestamp",
    )
    labels = images.select(
        "image_key",
        "isic_id",
        F.col("primary_dataset").alias("dataset"),
        "shared_class",
        "label_level",
        "malignant",
        "map_version",
        F.when(F.col("lesion_id").isNotNull(), F.concat(F.lit("lesion:"), F.col("lesion_id")))
        .otherwise(F.concat(F.lit("image:"), F.col("isic_id")))
        .alias("split_group"),
        "event_timestamp",
    )
    pairs = spark.table(f"{silver}.lesion_image_pairs")
    c = stats.select("isic_id", *[F.col(n).alias("clinical_" + n) for n in PAIR_STATS])
    d = stats.select("isic_id", *[F.col(n).alias("dermoscopic_" + n) for n in PAIR_STATS])
    first = Window.partitionBy("lesion_id").orderBy("clinical_isic_id")
    pair = (
        pairs.join(c.withColumnRenamed("isic_id", "clinical_isic_id"), "clinical_isic_id")
        .join(d.withColumnRenamed("isic_id", "dermoscopic_isic_id"), "dermoscopic_isic_id")
        .withColumn("_n", F.row_number().over(first))
        .filter("_n = 1")
    )
    pair_features = pair.select(
        "lesion_id",
        "dataset",
        "pair_rule",
        "day_gap",
        *[F.col("clinical_" + n) for n in PAIR_STATS],
        *[F.col("dermoscopic_" + n) for n in PAIR_STATS],
        *[(F.col("clinical_" + n) - F.col("dermoscopic_" + n)).alias("delta_" + n) for n in PAIR_STATS],
        "event_timestamp",
    )
    return {"source_image_features": features, "source_image_labels": labels, "lesion_pair_features": pair_features}


def counts(frame: DataFrame, column: str) -> dict:
    return {str(r[column]): r["count"] for r in frame.groupBy(column).count().orderBy(F.desc("count")).collect()}


def card(spark, silver: str, gold: str, source, reports: dict) -> dict:
    images = spark.table(f"{silver}.source_images").filter(F.col("primary_dataset") == source.dataset)
    listed = spark.table(f"{silver}.source_images").filter(F.array_contains("datasets", source.dataset))
    dup = spark.table(f"{silver}.source_duplicates").filter(
        (F.col("dataset_a") == source.dataset) | (F.col("dataset_b") == source.dataset)
    )
    overlap = spark.table(f"{silver}.source_lesion_overlap").filter(F.array_contains("datasets", source.dataset))
    pairs = spark.table(f"{silver}.lesion_image_pairs").filter(F.col("dataset") == source.dataset)
    stats = (
        spark.table(f"{gold}.source_image_features")
        .filter((F.col("dataset") == source.dataset) & F.col("has_image_stats"))
        .select("image_key")
        .distinct()
    )
    missing = images.select(
        *[
            F.sum(F.col(c).isNull().cast("int")).alias(c)
            for c in ("lesion_id", "patient_id", "age_approx", "sex", "anatom_site_1", "diagnosis_1")
        ]
    ).first()
    bronze = reports.get("bronze", {}).get("checks", {}).get("sources", {}).get(source.dataset, {})
    return {
        "dataset": source.dataset,
        "terms": source.terms,
        "licence_expected": list(source.licence_expected),
        "published": {"images": source.published_images, "source": source.published_source},
        "bronze": bronze,
        "listed_images": listed.count(),
        "primary_images": images.count(),
        "lesions": images.select("lesion_id").dropna().distinct().count(),
        "patients": images.select("patient_id").dropna().distinct().count(),
        "licence": counts(images, "licence"),
        "modality": counts(images, "modality"),
        "label_level": counts(images, "label_level"),
        "shared_class": counts(images.filter("label_level = 3"), "shared_class"),
        "malignant": counts(images, "malignant"),
        "fitzpatrick_skin_type": counts(
            images.filter(F.col("fitzpatrick_skin_type").isNotNull()), "fitzpatrick_skin_type"
        ),
        "missing": missing.asDict(),
        "also_listed_by": counts(
            listed.select(F.explode("datasets").alias("other")).filter(F.col("other") != source.dataset), "other"
        ),
        "duplicates": {
            f"{r.level} {r.dataset_a}/{r.dataset_b}": r["count"]
            for r in dup.groupBy("level", "dataset_a", "dataset_b").count().collect()
        },
        "shared_lesions": counts(overlap.select(F.array_join("datasets", "+").alias("with")), "with"),
        "pairs": counts(pairs, "pair_rule"),
        "images_with_statistics": stats.count(),
        "map_version": reports.get("silver", {}).get("map_version"),
    }


def markdown(c: dict) -> str:
    def num(value) -> str:
        return f"{value:,}" if isinstance(value, int) and not isinstance(value, bool) else str(value)

    def table(title: str, values: dict, unit: str = "Images") -> str:
        if not values:
            return f"**{title}:** none\n"
        rows = "\n".join(f"| {k} | {num(v)} |" for k, v in values.items())
        return f"**{title}**\n\n| Value | {unit} |\n|---|---:|\n{rows}\n"

    b = c["bronze"]
    lines = [
        f"# Data card: {c['dataset']}",
        "",
        "Counts from the lake (bronze, silver and gold of the multi-source jobs); no rows or images. "
        f"Terms: [{c['terms'].split('#')[1]}](../sources.md#{c['terms'].split('#')[1]}). "
        f"Taxonomy map version {c['map_version']}.",
        "",
        "| Count | Value |",
        "|---|---:|",
        f"| images listed by the source | {c['listed_images']:,} |",
        f"| images whose primary source this is | {c['primary_images']:,} |",
        f"| lesions, patients (primary images) | {c['lesions']:,}, {c['patients']:,} |",
        f"| published count | {num(c['published']['images'] or 'none')} |",
        f"| bronze rows minus published | {num(b.get('rows_minus_published', 'n/a'))} |",
        f"| list rows not in the snapshot | {num(b.get('list_rows_not_in_snapshot', 'n/a'))} |",
        f"| list attribution differs from the snapshot | {num(b.get('attribution_differs_from_list', 'n/a'))} |",
        f"| list licence differs from the snapshot | {num(b.get('licence_differs_from_list', 'n/a'))} |",
        f"| images with statistics | {c['images_with_statistics']:,} |",
        "",
        table("Licence", c["licence"]),
        table("Modality", c["modality"]),
        table("Label level (3 class, 1 benign/malignant only, 0 none)", c["label_level"]),
        table("Shared class (label level 3)", c["shared_class"]),
        table("Fitzpatrick skin type", c["fitzpatrick_skin_type"]),
        table("Missing values", c["missing"]),
        table("Also listed by", c["also_listed_by"]),
        table("Duplicate pairs (level, sources)", c["duplicates"], "Pairs"),
        table("Lesions shared with other sources", c["shared_lesions"], "Lesions"),
        table("Clinical-dermoscopic pairs", c["pairs"], "Pairs"),
    ]
    return "\n".join(lines).rstrip() + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--silver", default="lake.silver")
    parser.add_argument("--namespace", default="lake.gold")
    parser.add_argument("--reports", type=Path, default=Path("/reports"))
    args = parser.parse_args()
    run_id, run_at = str(uuid.uuid4()), datetime.now(UTC).replace(microsecond=0)
    spark = catalog_session("gold-sources", [args.namespace, args.silver])
    try:
        spark.sql(f"CREATE NAMESPACE IF NOT EXISTS {args.namespace}")
        silver_tables = [
            f"{args.silver}.{t}"
            for t in ("source_images", "source_image_stats", "lesion_image_pairs", "source_lesion_overlap")
        ]
        props = {"job": "gold-sources", "ingest-run-id": run_id, "source-tables": lineage(spark, silver_tables)}
        results = []
        for name, frame in build(spark, args.silver).items():
            table = f"{args.namespace}.{name}"
            business = [c for c in frame.columns if c != "event_timestamp"]
            frame = frame.withColumn("record_hash", record_hash([*business, "event_timestamp"])).withColumn(
                "ingested_at", F.lit(run_at)
            )
            spark.sql(ddl(args.namespace, name))
            frame = frame.select(*column_names(name))
            results.append(append_versions(spark, table, conform(spark, frame, table), KEYS[name], properties=props))
        loaded = {}
        for key, name in (
            ("bronze", "bronze-counts.json"),
            ("silver", "silver-counts.json"),
            ("dedup", "dedup-report.json"),
        ):
            path = args.reports / "sources" / name
            loaded[key] = json.loads(path.read_text()) if path.is_file() else {}
        cards = {}
        out = args.reports / "data-cards"
        if args.reports.is_dir():
            out.mkdir(exist_ok=True)
        for source in registry.runnable(registry.load()):
            c = card(spark, args.silver, args.namespace, source, loaded)
            cards[source.dataset] = {"primary_images": c["primary_images"], "listed_images": c["listed_images"]}
            if args.reports.is_dir():
                (out / f"{source.dataset}.json").write_text(json.dumps(c, indent=2, default=str) + "\n")
                (out / f"{source.dataset}.md").write_text(markdown(c))
        print(
            json.dumps(
                {"job": "gold-sources", "run_id": run_id, "tables": results, "cards": cards}, indent=2, default=str
            )
        )
        return 0
    finally:
        spark.stop()


if __name__ == "__main__":
    sys.exit(main())
