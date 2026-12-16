"""Gold feature tables keyed by entity + event_timestamp (docs/batch-design.md, section 4).

    lake.gold.image_features    entity image   (isic_id)    metadata, image statistics, clinic observation
    lake.gold.lesion_features   entity lesion  (lesion_id)  aggregates over the lesion's images and observations
    lake.gold.patient_features  entity patient (patient_id) SYNTHETIC clinic aggregates
    lake.gold.image_labels      labels for training sets (not a feature table: keeps the target out of features)

Versioned and insert-only (lake_merge.append_versions): a row per entity and feature state; an entity gets a new
row only when its features change, so history stays for point-in-time joins and a re-run writes nothing.
event_timestamp of a row = the newest event_timestamp of its inputs (no value newer than the row's time).
Lineage is table-level: source tables and snapshot ids as Iceberg snapshot summary properties.

Usage (job image): spark-submit gold.py
"""

from __future__ import annotations

import json
import sys
import uuid
from datetime import UTC, datetime

from lake_merge import append_versions, conform, current_snapshot, lineage, record_hash
from lake_session import lake_session
from pyspark.sql import DataFrame, SparkSession, Window
from pyspark.sql import functions as F
from pyspark.sql.types import StructType

NAMESPACE = "lake.gold"
IMAGE_FEATURES = f"{NAMESPACE}.image_features"
LESION_FEATURES = f"{NAMESPACE}.lesion_features"
PATIENT_FEATURES = f"{NAMESPACE}.patient_features"
IMAGE_LABELS = f"{NAMESPACE}.image_labels"
S_IMAGES = "lake.silver.isic_images"
S_JOINED = "lake.silver.image_clinical"
S_CLINIC = "lake.silver.clinic_observations"
S_STATS = "lake.silver.image_stats"
STAT_FEATURES = [
    "mean_r",
    "mean_g",
    "mean_b",
    "std_r",
    "std_g",
    "std_b",
    "luminance_mean",
    "luminance_std",
    "saturation_mean",
    "sharpness",
    "dark_border_ratio",
]
CONVENTION = ("event_timestamp", "ingested_at", "ingest_run_id", "record_hash")
LICENCE = "ISIC-derived values: CC-BY-NC (non-commercial, attribution to the ISIC contributors)."
SYNTHETIC = "Clinic values are SYNTHETIC (clinic-db seed): no real patients, no medical signal."
SPEC = {  # table: (entity keys, partition column or None, comment)
    IMAGE_FEATURES: (
        ["isic_id"],
        "dataset_id",
        f"Gold: features per image (Feast entity image). {LICENCE} {SYNTHETIC}",
    ),
    LESION_FEATURES: (["lesion_id"], None, f"Gold: features per lesion (Feast entity lesion). {LICENCE} {SYNTHETIC}"),
    PATIENT_FEATURES: (
        ["patient_id"],
        None,
        f"Gold: features per SYNTHETIC patient (Feast entity patient). {SYNTHETIC}",
    ),
    IMAGE_LABELS: (["isic_id"], "dataset_id", f"Gold: labels per image for training sets, not features. {LICENCE}"),
}


def create_table(spark: SparkSession, table: str, schema: StructType, required: list[str]) -> None:
    """CREATE TABLE IF NOT EXISTS from the frame's schema: keys and convention columns NOT NULL."""
    keys, partition, comment = SPEC[table]
    columns = ",\n    ".join(
        f"{f.name} {f.dataType.simpleString().upper()}{' NOT NULL' if f.name in required else ''}"
        + (" COMMENT 'entity key'" if f.name in keys else "")
        for f in schema.fields
    )
    spark.sql(
        f"CREATE TABLE IF NOT EXISTS {table} (\n    {columns}\n) USING iceberg"
        + (f" PARTITIONED BY ({partition})" if partition else "")
        + f" COMMENT '{comment}'"
        + " TBLPROPERTIES ('format-version' = '2', 'write.parquet.compression-codec' = 'zstd')"
    )


def finish(frame: DataFrame, run_id: str, run_at: datetime) -> DataFrame:
    business = [c for c in frame.columns if c != "event_timestamp"]
    return (
        frame.withColumn("record_hash", record_hash([*business, "event_timestamp"]))
        .withColumn("ingested_at", F.lit(run_at))
        .withColumn("ingest_run_id", F.lit(run_id))
    )


def build(spark: SparkSession) -> dict[str, DataFrame]:
    images = spark.table(S_IMAGES)
    joined = spark.table(S_JOINED)
    clinic = spark.table(S_CLINIC)
    stats = spark.table(S_STATS).select(
        "isic_id", "width", "height", "aspect_ratio", "file_bytes", "dhash", *STAT_FEATURES,
        F.col("event_timestamp").alias("stats_event_timestamp"),
    )  # fmt: skip
    first_seen = clinic.select("observation_id", "lesion_first_seen_at")

    image = (
        joined.join(stats, "isic_id", "left")
        .join(first_seen, "observation_id", "left")
        .select(
            "isic_id",
            "lesion_id",
            "patient_id",
            "dataset_id",
            "age_approx",
            "sex",
            "anatom_site_general",
            "pixels_x",
            "pixels_y",
            "file_bytes",
            "aspect_ratio",
            *STAT_FEATURES,
            "dhash",
            "has_clinic_observation",
            "diameter_mm",
            "itch",
            "bleeding",
            "changed_recently",
            "fitzpatrick_skin_type",
            F.datediff("observed_at", "lesion_first_seen_at").alias("days_since_lesion_first_seen"),
            "clinic_data_origin",
            F.greatest("event_timestamp", "stats_event_timestamp").alias("event_timestamp"),
        )
    )

    canonical = Window.partitionBy("lesion_id").orderBy("isic_id")
    per_image = image.withColumn("_n", F.row_number().over(canonical)).withColumn(
        "_demographics", F.concat_ws("|", F.coalesce(F.col("sex"), F.lit("-")), F.col("age_approx").cast("string"))
    )
    lesion = (
        per_image.join(joined.select("isic_id", "observed_at", "visit_id"), "isic_id", "left")
        .filter(F.col("lesion_id").isNotNull())
        .groupBy("lesion_id")
        .agg(
            F.first(F.when(F.col("_n") == 1, F.col("patient_id")), ignorenulls=True).alias("patient_id"),
            F.first(F.when(F.col("_n") == 1, F.col("anatom_site_general")), ignorenulls=True).alias("site"),
            F.count("*").alias("n_images"),
            F.sum(F.col("has_clinic_observation").cast("int")).alias("n_observations"),
            F.countDistinct("visit_id").alias("n_visits"),
            F.max("diameter_mm").alias("max_diameter_mm"),
            F.max(F.col("bleeding").cast("int")).cast("boolean").alias("any_bleeding"),
            F.max(F.col("itch").cast("int")).cast("boolean").alias("any_itch"),
            F.datediff(F.max("observed_at"), F.min("observed_at")).alias("days_followed"),
            *[F.avg(c).alias(f"avg_{c}") for c in STAT_FEATURES],
            (F.countDistinct("_demographics") - 1).alias("n_metadata_conflicts"),
            F.max("event_timestamp").alias("event_timestamp"),
        )
    )

    patient = clinic.groupBy("patient_id").agg(
        F.countDistinct("lesion_id").alias("n_lesions"),
        F.countDistinct("visit_id").alias("n_visits"),
        F.count("*").alias("n_observations"),
        F.first("patient_sex").alias("sex"),
        F.first("fitzpatrick_skin_type").alias("fitzpatrick_skin_type"),
        (F.year(F.max("visit_at")) - F.first("patient_birth_year")).alias("age_at_last_visit"),
        F.datediff(F.max("visit_at"), F.min("visit_at")).alias("days_between_first_and_last_visit"),
        F.max("event_timestamp").alias("event_timestamp"),
    )

    labels = images.select(
        "isic_id",
        "lesion_id",
        "patient_id",
        "dataset_id",
        "diagnosis_1",
        "diagnosis_ham7",
        "diagnosis_milk11",
        "is_malignant",
        "diagnosis_confirm_type",
        "event_timestamp",
    )
    return {IMAGE_FEATURES: image, LESION_FEATURES: lesion, PATIENT_FEATURES: patient, IMAGE_LABELS: labels}


def main() -> int:
    run_id = str(uuid.uuid4())
    run_at = datetime.now(UTC).replace(microsecond=0)
    spark = lake_session("gold")
    try:
        spark.sql(f"CREATE NAMESPACE IF NOT EXISTS {NAMESPACE}")
        frames = build(spark)
        sources = {
            IMAGE_FEATURES: [S_JOINED, S_STATS, S_CLINIC],
            LESION_FEATURES: [S_JOINED, S_STATS, S_CLINIC],
            PATIENT_FEATURES: [S_CLINIC],
            IMAGE_LABELS: [S_IMAGES],
        }
        results = []
        for table, frame in frames.items():
            keys = SPEC[table][0]
            frame = finish(frame, run_id, run_at)
            create_table(spark, table, frame.schema, [*keys, *CONVENTION])
            frame = conform(spark, frame, table)
            props = {"job": "gold", "ingest-run-id": run_id, "source-tables": lineage(spark, sources[table])}
            results.append(append_versions(spark, table, frame, keys, properties=props))
        summary = {
            "job": "gold",
            "run_id": run_id,
            "tables": results,
            "current_snapshots": {t: current_snapshot(spark, t) for t in frames},
        }
        print(json.dumps(summary, indent=2, default=str))
        return 0
    finally:
        spark.stop()


if __name__ == "__main__":
    sys.exit(main())
