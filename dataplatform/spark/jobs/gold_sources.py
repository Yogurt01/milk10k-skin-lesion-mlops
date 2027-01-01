"""Gold of the multi-source silver, and one data card per source (docs/multi-source-design.md, section 8).

Tables in <namespace> (default lake.gold), versioned and insert-only like gold.py (append_versions):
    source_image_features  entity source_image (image_key): source, modality, licence, patient metadata,
                           Fitzpatrick type where the source has it, ISIC 2024 tile type, image statistics
    source_image_labels    shared class, label level, malignant and the split group (the lesion, so images of a
                           lesion shared by two sources stay in one split), the original diagnoses, the ISIC 2018
                           test or validation flag and the duplicate flags; not a feature table
    lesion_pair_features   entity lesion (lesion_id): every MILK10k clinical-dermoscopic pair, with the two images'
                           statistics and their difference (clinical minus dermoscopic) where both have statistics
                           (has_stats), empty otherwise

Data cards: <reports>/data-cards/<dataset>.json and .md from the tables and the bronze, silver and dedup reports
in <reports>/sources/ (Markdown: source_cards.py). Counts only: no rows, no images. Differences to the published
counts are listed. Without a reports folder (GKE) each card is printed as one log line starting DATA_CARD.

Usage (job image): spark-submit gold_sources.py [--silver lake.silver] [--namespace lake.gold]
    [--isic2018 /source/isic_collections_ham_splits]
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
from source_cards import markdown, notes
from source_gold_ddl import (
    BUILD_TABLE,
    KEY_SEPARATOR,
    KEYS,
    PAIR_STATS,
    STATS,
    build_ddl,
    column_names,
    ddl,
    missing_columns,
)
from sources import registry

CARD_PREFIX = "DATA_CARD "
FITZPATRICK = {"I": 1, "II": 2, "III": 3, "IV": 4, "V": 5, "VI": 6}


def best_stats(stats: DataFrame) -> DataFrame:
    """One statistics row per image: the lake object first, else the MILK10k folder copy."""
    order = F.when(F.col("image_origin") == "lake_object", 0).otherwise(1)
    return (
        stats.withColumn("_n", F.row_number().over(Window.partitionBy("isic_id").orderBy(order)))
        .filter("_n = 1")
        .select("isic_id", "image_origin", "file_bytes", "aspect_ratio", *STATS)
    )


ISIC2018_LISTS = {67: "test", 73: "validation"}  # ISIC 2018 Task 3 test and validation (docs/multi-source.md)


def isic2018_splits(spark, lists: str | None) -> DataFrame:
    """isic_id and isic2018_split ("test" or "validation") from the two collection lists in <lists>; empty without
    a folder. An id in both lists fails the build."""
    schema = "isic_id string, isic2018_split string"
    if not lists:
        return spark.createDataFrame([], schema)
    parts = [
        spark.read.option("header", True)
        .csv(f"{lists.rstrip('/')}/collection_{c}.csv")
        .select("isic_id", F.lit(name).alias("isic2018_split"))
        for c, name in ISIC2018_LISTS.items()
    ]
    frame = parts[0].unionByName(parts[1]).distinct()
    if frame.groupBy("isic_id").count().filter("count > 1").limit(1).count():
        raise ValueError("an ISIC 2018 id is in both the test and the validation list")
    return frame


def near_duplicates(spark, silver: str) -> DataFrame:
    """Per image: in an exact (sha256) pair, the smallest dHash distance to another image, and whether such a pair
    crosses two sources; from source_duplicates (the pairs within the dedup threshold)."""
    dup = spark.table(f"{silver}.source_duplicates").filter(F.col("level").isin("sha256", "dhash"))
    sides = dup.select(F.col("isic_id_a").alias("isic_id"), "level", "distance", "dataset_a", "dataset_b").unionByName(
        dup.select(F.col("isic_id_b").alias("isic_id"), "level", "distance", "dataset_a", "dataset_b")
    )
    dhash = F.col("level") == "dhash"
    return sides.groupBy("isic_id").agg(
        F.max((F.col("level") == "sha256").cast("int")).cast("boolean").alias("exact_duplicate"),
        F.min(F.when(dhash, F.col("distance"))).cast("int").alias("near_dup_min_distance"),
        F.max((dhash & (F.col("dataset_a") != F.col("dataset_b"))).cast("int"))
        .cast("boolean")
        .alias("near_dup_cross_source"),
    )


def build(spark, silver: str, isic2018: str | None = None) -> dict[str, DataFrame]:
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
        "lesion_id",
        "object_uri",
        "event_timestamp",
    )
    near = near_duplicates(spark, silver)
    labels = (
        images.join(isic2018_splits(spark, isic2018), "isic_id", "left")
        .join(near, "isic_id", "left")
        .select(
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
            "diagnosis_1",
            "diagnosis_2",
            "diagnosis_3",
            "diagnosis_confirm_type",
            "isic2018_split",
            F.coalesce(F.col("exact_duplicate"), F.lit(False)).alias("exact_duplicate"),
            "near_dup_min_distance",
            F.coalesce(F.col("near_dup_cross_source"), F.lit(False)).alias("near_dup_cross_source"),
            "event_timestamp",
        )
    )
    # Every pair of silver lesion_image_pairs, of every dataset: the statistics are joined where they exist (left
    # join), so a pair whose images have none keeps its row with empty statistics and has_stats false. A lesion can
    # have several pairs; a clinical image is in one pair only (the key is lesion_id, clinical_isic_id).
    pairs = spark.table(f"{silver}.lesion_image_pairs")
    c = stats.select("isic_id", *[F.col(n).alias("clinical_" + n) for n in PAIR_STATS])
    d = stats.select("isic_id", *[F.col(n).alias("dermoscopic_" + n) for n in PAIR_STATS])
    first = Window.partitionBy("lesion_id", "clinical_isic_id").orderBy("dermoscopic_isic_id")
    pair = (
        pairs.join(c.withColumnRenamed("isic_id", "clinical_isic_id"), "clinical_isic_id", "left")
        .join(d.withColumnRenamed("isic_id", "dermoscopic_isic_id"), "dermoscopic_isic_id", "left")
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
        "clinical_isic_id",
        "dermoscopic_isic_id",
        (F.col("clinical_" + PAIR_STATS[0]).isNotNull() & F.col("dermoscopic_" + PAIR_STATS[0]).isNotNull()).alias(
            "has_stats"
        ),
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
        "catalog": silver.split(".")[0],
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
        "notes": notes().get(source.dataset, []),
    }


def write(
    spark, frames: dict[str, DataFrame], namespace: str, run_at: datetime, props: dict, build_id: str | None = None
) -> tuple[list[dict], dict]:
    """Appends a version per changed entity to each gold table (created, or given the new columns, first), then
    records the build's entities (record_build). Returns the per-table results and the build record."""
    results, builds = [], {}
    for name, frame in frames.items():
        table = f"{namespace}.{name}"
        business = [c for c in frame.columns if c != "event_timestamp"]
        frame = frame.withColumn("record_hash", record_hash([*business, "event_timestamp"])).withColumn(
            "ingested_at", F.lit(run_at)
        )
        spark.sql(ddl(namespace, name))
        added = missing_columns(name, spark.table(table).columns)
        if added:  # an older gold table: the new columns are added, its old rows keep them empty
            spark.sql(f"ALTER TABLE {table} ADD COLUMNS ({', '.join(added)})")
        # computed once: the append and the build record both read this checkpoint
        frame = conform(spark, frame.select(*column_names(name)), table).localCheckpoint(eager=True)
        results.append(append_versions(spark, table, frame, KEYS[name], properties=props))
        builds[name] = frame
    return results, record_build(spark, namespace, builds, build_id or str(uuid.uuid4()), run_at, props)


def record_build(spark, namespace: str, frames: dict[str, DataFrame], build_id: str, run_at, props: dict) -> dict:
    """Appends the entity keys of this build to build_entities, per table, unless the set equals the table's latest
    build (same fingerprint: count and an order-free sum of key hashes), so a rerun of the same gold changes
    nothing. Returns, per table, the build the export will use and its entity count."""
    table = f"{namespace}.{BUILD_TABLE}"
    spark.sql(build_ddl(namespace))
    builds = spark.table(table).select("table_name", "build_id", "built_at", "fingerprint").distinct().collect()
    out = {}
    for name, frame in frames.items():
        keys = frame.select(F.concat_ws(KEY_SEPARATOR, *KEYS[name]).alias("entity_key")).distinct()
        row = keys.agg(
            F.count("*").alias("n"), F.sum(F.xxhash64("entity_key").cast("decimal(38,0)")).alias("s")
        ).first()
        fingerprint = f"{row.n}-{row.s or 0}"
        mine = sorted((b for b in builds if b.table_name == name), key=lambda b: (b.built_at, b.build_id))
        if mine and mine[-1].fingerprint == fingerprint:
            out[name] = {"build_id": mine[-1].build_id, "entities": row.n, "membership": "unchanged"}
            continue
        writer = keys.select(
            F.lit(build_id).alias("build_id"),
            F.lit(name).alias("table_name"),
            "entity_key",
            F.lit(fingerprint).alias("fingerprint"),
            F.lit(run_at).cast("timestamp").alias("built_at"),
        ).writeTo(table)
        for key, value in props.items():
            writer = writer.option(f"snapshot-property.{key}", value)
        writer.append()
        out[name] = {"build_id": build_id, "entities": row.n, "membership": "appended"}
    return out


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--silver", default="lake.silver")
    parser.add_argument("--namespace", default="lake.gold")
    parser.add_argument("--reports", type=Path, default=Path("/reports"))
    parser.add_argument("--isic2018", help="folder with collection_67.csv and collection_73.csv (ISIC 2018 lists)")
    args = parser.parse_args()
    run_id, run_at = str(uuid.uuid4()), datetime.now(UTC).replace(microsecond=0)
    spark = catalog_session("gold-sources", [args.namespace, args.silver])
    try:
        spark.sql(f"CREATE NAMESPACE IF NOT EXISTS {args.namespace}")
        silver_tables = [
            f"{args.silver}.{t}"
            for t in (
                "source_images",
                "source_image_stats",
                "lesion_image_pairs",
                "source_lesion_overlap",
                "source_duplicates",
            )
        ]
        props = {"job": "gold-sources", "ingest-run-id": run_id, "source-tables": lineage(spark, silver_tables)}
        frames = build(spark, args.silver, args.isic2018)
        results, builds = write(spark, frames, args.namespace, run_at, props, build_id=run_id)
        pairs_by = lambda frame: {r.dataset: r["count"] for r in frame.groupBy("dataset").count().collect()}  # noqa: E731
        print(
            "GOLD_BUILD "
            + json.dumps(
                {
                    "build_id": run_id,
                    "tables": builds,
                    "silver_pairs_by_dataset": pairs_by(spark.table(f"{args.silver}.lesion_image_pairs")),
                    "gold_pairs_by_dataset": pairs_by(frames["lesion_pair_features"]),
                }
            ),
            flush=True,
        )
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
            else:  # GKE: no reports folder; tools/render_data_cards.py writes the cards from these log lines
                print(CARD_PREFIX + json.dumps(c, default=str), flush=True)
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
