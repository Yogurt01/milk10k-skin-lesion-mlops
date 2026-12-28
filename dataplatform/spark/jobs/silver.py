"""Silver: cleaned, deduplicated ISIC images, the clinic-db observations read over JDBC, and their join.

Tables (docs/batch-design.md, section 3):
    lake.silver.isic_images            one row per unique image (dedup by sha256), diagnosis mapped with the
                                       versioned reference file reference/diagnosis_map.csv
    lake.silver.isic_image_duplicates  images dropped because another image has the same sha256
    lake.silver.clinic_observations    clinic-db (SYNTHETIC) observation + visit + lesion + patient, read over JDBC
                                       with the read-only account
    lake.silver.image_clinical         isic_images LEFT JOIN clinic_observations on isic_id

Every table: entity keys, event_timestamp, ingested_at, ingest_run_id, record_hash. Lineage is table-level: each
write records its source tables and snapshot ids as Iceberg snapshot summary properties. Writes are idempotent
(lake_merge.upsert): an unchanged input writes nothing and creates no snapshot. The join is reconciled before
anything is written; a mismatch stops the job (exit 1).

Usage (job image): spark-submit silver.py [--reference /opt/dataplatform/reference] [--reports /reports]

Full set (docs/gke-design.md §3.2): spark-submit silver.py --bronze-namespace lakegcs.bronze --silver-namespace
lakegcs.silver --full. The same code with the full parameter set: diagnosis_1 and the mapped classes may be NULL
(20,057 snapshot images have no diagnosis_1, 488,443 no diagnosis_3), and an image whose diagnoses have no row in
the map keeps NULL classes and is counted (unmapped_diagnosis_rows) instead of stopping the job.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import uuid
from datetime import UTC, datetime
from pathlib import Path

from batch_rules import SEXES, load_diagnosis_map, reconcile
from catalog_session import catalog_session
from lake_merge import conform, current_snapshot, lineage, record_hash, upsert
from lake_session import required_env
from pyspark.sql import DataFrame, SparkSession, Window
from pyspark.sql import functions as F

NAMESPACE = "lake.silver"
IMAGES = f"{NAMESPACE}.isic_images"
DUPLICATES = f"{NAMESPACE}.isic_image_duplicates"
CLINIC = f"{NAMESPACE}.clinic_observations"
JOINED = f"{NAMESPACE}.image_clinical"
BRONZE_METADATA = "lake.bronze.isic_metadata"
BRONZE_IMAGES = "lake.bronze.isic_image_objects"
CLINIC_URL = "jdbc:postgresql://clinic-db:5432/clinic"
KEYS = ["dataset_id", "isic_id"]

PROPS = "TBLPROPERTIES ('format-version' = '2', 'write.parquet.compression-codec' = 'zstd')"
CONVENTION = """
    event_timestamp TIMESTAMP NOT NULL COMMENT 'when the facts of this row became true (UTC); see batch-design.md 3.5',
    ingested_at TIMESTAMP NOT NULL COMMENT 'first write of this row (UTC)',
    ingest_run_id STRING NOT NULL COMMENT 'run that last wrote this row',
    record_hash STRING NOT NULL COMMENT 'sha256 of the business columns and event_timestamp'
"""
LICENCE = "Licence of ISIC-derived columns: CC-BY-NC (non-commercial, attribution in the attribution column)."
SYNTHETIC = "Clinic columns are SYNTHETIC (clinic-db seed), not real patient data and without medical signal."


def build_ddl(full: bool = False) -> dict[str, str]:
    """CREATE TABLE statements for the current table names; full: the diagnosis columns become nullable."""
    ddl = {
        IMAGES: f"""
CREATE TABLE IF NOT EXISTS {IMAGES} (
    isic_id STRING NOT NULL COMMENT 'entity key: image',
    lesion_id STRING COMMENT 'entity key: lesion',
    patient_id STRING COMMENT 'entity key: patient (NULL in the ISIC sample)',
    dataset_id STRING NOT NULL COMMENT 'source package (partition)',
    source_dataset STRING NOT NULL,
    object_uri STRING NOT NULL,
    object_key STRING NOT NULL,
    bytes BIGINT NOT NULL,
    sha256 STRING NOT NULL COMMENT 'image content; unique in this table',
    licence STRING NOT NULL,
    licence_level STRING NOT NULL,
    attribution STRING,
    copyright_license STRING,
    age_approx INT,
    sex STRING COMMENT 'female / male / NULL',
    anatom_site_general STRING COMMENT 'anatom_site_1 in lower snake case',
    anatom_site_1 STRING,
    anatom_site_2 STRING,
    anatom_site_3 STRING,
    anatom_site_special STRING,
    concomitant_biopsy BOOLEAN,
    melanocytic BOOLEAN,
    diagnosis_1 STRING NOT NULL COMMENT 'original ISIC text',
    diagnosis_2 STRING COMMENT 'original ISIC text',
    diagnosis_3 STRING COMMENT 'original ISIC text',
    diagnosis_ham7 STRING NOT NULL COMMENT 'HAM10000 class code, from reference/diagnosis_map.csv',
    diagnosis_milk11 STRING NOT NULL COMMENT 'phase 1 model class (MILK10k), from reference/diagnosis_map.csv',
    diagnosis_map_version INT NOT NULL,
    is_malignant BOOLEAN COMMENT 'from diagnosis_1; NULL for Indeterminate',
    diagnosis_confirm_type STRING,
    image_type STRING,
    pixels_x INT,
    pixels_y INT,
    {CONVENTION}
) USING iceberg PARTITIONED BY (dataset_id)
COMMENT 'Silver: one row per unique ISIC image, cleaned and deduplicated by sha256. {LICENCE}'
{PROPS}""",
        DUPLICATES: f"""
CREATE TABLE IF NOT EXISTS {DUPLICATES} (
    isic_id STRING NOT NULL COMMENT 'entity key: the dropped image',
    lesion_id STRING,
    patient_id STRING,
    dataset_id STRING NOT NULL,
    duplicate_of_isic_id STRING NOT NULL COMMENT 'the kept image (lowest isic_id with this sha256)',
    sha256 STRING NOT NULL,
    same_lesion BOOLEAN NOT NULL,
    same_labels BOOLEAN NOT NULL COMMENT 'diagnosis_1..3 equal to the kept image',
    reason STRING NOT NULL,
    {CONVENTION}
) USING iceberg
COMMENT 'Silver: images dropped by the dedup (same content as a kept image). {LICENCE}'
{PROPS}""",
        CLINIC: f"""
CREATE TABLE IF NOT EXISTS {CLINIC} (
    observation_id BIGINT NOT NULL COMMENT 'clinic-db key',
    isic_id STRING NOT NULL COMMENT 'entity key: image (real ISIC id)',
    lesion_id STRING NOT NULL COMMENT 'entity key: lesion (real ISIC id)',
    patient_id STRING NOT NULL COMMENT 'entity key: patient (SYNTHETIC)',
    visit_id BIGINT NOT NULL,
    visit_at TIMESTAMP NOT NULL,
    visit_type STRING NOT NULL,
    observed_at TIMESTAMP NOT NULL,
    diameter_mm DECIMAL(4,1) NOT NULL,
    itch BOOLEAN NOT NULL,
    bleeding BOOLEAN NOT NULL,
    changed_recently BOOLEAN NOT NULL,
    body_site STRING,
    lesion_first_seen_at TIMESTAMP NOT NULL,
    patient_sex STRING,
    patient_birth_year INT,
    fitzpatrick_skin_type INT NOT NULL,
    clinic_data_origin STRING NOT NULL COMMENT 'synthetic',
    {CONVENTION}
) USING iceberg PARTITIONED BY (years(observed_at))
COMMENT 'Silver: clinic-db observations with visit, lesion and patient (JDBC). {SYNTHETIC}'
{PROPS}""",
        JOINED: f"""
CREATE TABLE IF NOT EXISTS {JOINED} (
    isic_id STRING NOT NULL COMMENT 'entity key: image',
    lesion_id STRING COMMENT 'entity key: lesion',
    patient_id STRING COMMENT 'entity key: patient (from clinic-db; NULL without observation)',
    dataset_id STRING NOT NULL,
    age_approx INT,
    sex STRING,
    anatom_site_general STRING,
    diagnosis_1 STRING NOT NULL,
    diagnosis_ham7 STRING NOT NULL,
    diagnosis_milk11 STRING NOT NULL,
    is_malignant BOOLEAN,
    pixels_x INT,
    pixels_y INT,
    has_clinic_observation BOOLEAN NOT NULL,
    observation_id BIGINT,
    visit_id BIGINT,
    visit_at TIMESTAMP,
    visit_type STRING,
    observed_at TIMESTAMP,
    diameter_mm DECIMAL(4,1),
    itch BOOLEAN,
    bleeding BOOLEAN,
    changed_recently BOOLEAN,
    fitzpatrick_skin_type INT,
    patient_birth_year INT,
    clinic_data_origin STRING,
    isic_event_timestamp TIMESTAMP NOT NULL,
    clinic_event_timestamp TIMESTAMP,
    {CONVENTION}
) USING iceberg PARTITIONED BY (dataset_id)
COMMENT 'Silver: every unique image LEFT JOIN its clinic observation. {LICENCE} {SYNTHETIC}'
{PROPS}""",
    }
    if full:
        for table in (IMAGES, JOINED):
            for column in ("diagnosis_1", "diagnosis_ham7", "diagnosis_milk11", "diagnosis_map_version"):
                ddl[table] = re.sub(rf"(\n    {column} [A-Z]+) NOT NULL", r"\1", ddl[table])
    return ddl


DDL = build_ddl()


def configure(silver_namespace: str, bronze_namespace: str, full: bool) -> None:
    """Point the job at other namespaces (the full-set warehouse, or a test namespace)."""
    global NAMESPACE, IMAGES, DUPLICATES, CLINIC, JOINED, BRONZE_METADATA, BRONZE_IMAGES, DDL
    for name in (silver_namespace, bronze_namespace):
        if not re.fullmatch(r"(lake|lakegcs)\.[a-z][a-z0-9_]*", name):
            raise SystemExit(f"namespace must look like lake.<name> or lakegcs.<name>, got {name!r}")
    NAMESPACE = silver_namespace
    IMAGES, DUPLICATES = f"{NAMESPACE}.isic_images", f"{NAMESPACE}.isic_image_duplicates"
    CLINIC, JOINED = f"{NAMESPACE}.clinic_observations", f"{NAMESPACE}.image_clinical"
    BRONZE_METADATA, BRONZE_IMAGES = f"{bronze_namespace}.isic_metadata", f"{bronze_namespace}.isic_image_objects"
    DDL = build_ddl(full)


def with_lineage(frame: DataFrame, run_id: str, run_at: datetime) -> DataFrame:
    business = [c for c in frame.columns if c != "event_timestamp"]
    return (
        frame.withColumn("record_hash", record_hash([*business, "event_timestamp"]))
        .withColumn("ingested_at", F.lit(run_at))
        .withColumn("ingest_run_id", F.lit(run_id))
    )


def site_general(column: str):
    """Spark version of batch_rules.site_general (same result; tested in tests/spark)."""
    lowered = F.regexp_replace(F.lower(F.col(column)), r"\band\b", " ")
    return F.nullif(F.regexp_replace(F.regexp_replace(lowered, r"[^a-z0-9]+", "_"), r"^_+|_+$", ""), F.lit(""))


def diagnosis_map_frame(spark: SparkSession, path: Path) -> DataFrame:
    rows = load_diagnosis_map(path)
    return spark.createDataFrame(
        [
            (r.diagnosis_1, r.diagnosis_2, r.diagnosis_3, r.diagnosis_ham7, r.diagnosis_milk11, r.map_version)
            for r in rows
        ],
        "m_d1 string, m_d2 string, m_d3 string, diagnosis_ham7 string, diagnosis_milk11 string, "
        "diagnosis_map_version int",
    )


def build_images(
    spark: SparkSession, diagnosis_map: DataFrame, full: bool = False
) -> tuple[DataFrame, DataFrame, dict]:
    """Bronze -> cleaned images, split into kept and dropped (same sha256). Returns frames and dedup stats."""
    meta = spark.table(BRONZE_METADATA)
    objects = spark.table(BRONZE_IMAGES)
    stats = {"bronze_metadata_rows": meta.count(), "bronze_image_rows": objects.count()}
    stats["dup_key_rows"] = stats["bronze_image_rows"] - objects.select(*KEYS).distinct().count()

    o = objects.select(
        *KEYS,
        F.col("lesion_id").alias("o_lesion_id"),
        "patient_id",
        "source_dataset",
        "object_uri",
        "object_key",
        "bytes",
        "sha256",
        "licence",
        "licence_level",
        F.col("attribution").alias("o_attribution"),
        F.col("event_timestamp").alias("o_event_timestamp"),
    )
    m = meta.drop("patient_id", "ingested_at", "ingest_run_id", "record_hash", "source_file", "source_file_sha256")
    m = m.drop("source_package_sha256")
    # only the columns silver keeps: the full set's metadata has 17 more, and its fitzpatrick_skin_type would clash
    # with the clinic column of that name (no-op on the sample, whose metadata columns are all in the table)
    kept_columns = set(re.findall(r"^    ([a-z_0-9]+) [A-Z]", DDL[IMAGES], flags=re.MULTILINE))
    m = m.select([c for c in m.columns if c in kept_columns])
    joined = m.join(o, on=KEYS, how="inner")
    stats["metadata_image_join_rows"] = joined.count()
    stats["lesion_id_disagreements_bronze"] = joined.filter(
        ~F.col("lesion_id").eqNullSafe(F.col("o_lesion_id"))
    ).count()
    stats["event_timestamp_disagreements_bronze"] = joined.filter(
        F.col("event_timestamp") != F.col("o_event_timestamp")
    ).count()

    sex = F.lower(F.trim(F.col("sex")))
    cleaned = joined.withColumn("sex", sex).withColumn("anatom_site_general", site_general("anatom_site_1"))
    bad_sex = cleaned.filter(F.col("sex").isNotNull() & ~F.col("sex").isin(*SEXES)).count()
    bad_age = cleaned.filter((F.col("age_approx") < 0) | (F.col("age_approx") > 100)).count()
    if bad_sex or bad_age:
        raise SystemExit(f"cleaning: {bad_sex} unknown sex values, {bad_age} ages outside 0-100")

    mapped = cleaned.join(
        F.broadcast(diagnosis_map),
        on=(
            F.col("diagnosis_1").eqNullSafe(F.col("m_d1"))
            & F.col("diagnosis_2").eqNullSafe(F.col("m_d2"))
            & F.col("diagnosis_3").eqNullSafe(F.col("m_d3"))
        ),
        how="left",
    ).drop("m_d1", "m_d2", "m_d3")
    unmapped = mapped.filter(F.col("diagnosis_ham7").isNull())
    stats["unmapped_diagnosis_rows"] = unmapped.count()
    if stats["unmapped_diagnosis_rows"] and not full:
        combos = [tuple(r) for r in unmapped.select("diagnosis_1", "diagnosis_2", "diagnosis_3").distinct().collect()]
        raise SystemExit(f"diagnosis_map.csv has no row for {combos}")
    mapped = mapped.withColumn(
        "is_malignant",
        F.when(F.col("diagnosis_1") == "Malignant", True).when(F.col("diagnosis_1") == "Benign", False),
    )

    by_content = Window.partitionBy("sha256").orderBy("isic_id")
    ranked = mapped.withColumn("_rank", F.row_number().over(by_content)).withColumn(
        "_kept_isic_id", F.first("isic_id").over(by_content)
    )
    kept = ranked.filter("_rank = 1").drop("_rank", "_kept_isic_id")
    first = kept.select(
        F.col("sha256").alias("k_sha256"),
        F.col("lesion_id").alias("k_lesion_id"),
        F.col("diagnosis_1").alias("k_d1"),
        F.col("diagnosis_2").alias("k_d2"),
        F.col("diagnosis_3").alias("k_d3"),
    )
    dropped = (
        ranked.filter("_rank > 1")
        .join(first, F.col("sha256") == F.col("k_sha256"))
        .select(
            "isic_id",
            "lesion_id",
            "patient_id",
            "dataset_id",
            F.col("_kept_isic_id").alias("duplicate_of_isic_id"),
            "sha256",
            F.col("lesion_id").eqNullSafe(F.col("k_lesion_id")).alias("same_lesion"),
            (
                F.col("diagnosis_1").eqNullSafe(F.col("k_d1"))
                & F.col("diagnosis_2").eqNullSafe(F.col("k_d2"))
                & F.col("diagnosis_3").eqNullSafe(F.col("k_d3"))
            ).alias("same_labels"),
            F.lit("exact_sha256").alias("reason"),
            "event_timestamp",
        )
    )
    stats["dup_sha256_groups"] = ranked.filter("_rank > 1").select("sha256").distinct().count()
    stats["dup_sha256_rows_dropped"] = dropped.count()
    stats["silver_images"] = kept.count()
    return kept.drop("o_lesion_id", "o_attribution", "o_event_timestamp"), dropped, stats


def clinic_reader(spark: SparkSession):
    return (
        spark.read.format("jdbc")
        .option("url", CLINIC_URL)
        .option("driver", "org.postgresql.Driver")
        .option("user", required_env("CLINIC_READER_USER"))
        .option("password", required_env("CLINIC_READER_PASSWORD"))
        .option("fetchsize", 1000)
    )


def read_clinic_table(spark: SparkSession, table: str, partition_column: str | None = None) -> DataFrame:
    """One clinic-db table over JDBC (read-only account); large tables in 2 partitions by their numeric key."""
    reader = clinic_reader(spark).option("dbtable", f"clinic.{table}")
    if partition_column:
        query = f"SELECT min({partition_column}) AS lo, max({partition_column}) AS hi FROM clinic.{table}"
        bounds = clinic_reader(spark).option("query", query).load().first()
        reader = (
            reader.option("partitionColumn", partition_column)
            .option("lowerBound", int(bounds.lo))
            .option("upperBound", int(bounds.hi) + 1)
            .option("numPartitions", 2)
        )
    return reader.load()


def build_clinic(spark: SparkSession) -> tuple[DataFrame, dict, str]:
    observations = read_clinic_table(spark, "lesion_observations", "observation_id")
    visits = read_clinic_table(spark, "visits", "visit_id")
    lesions = read_clinic_table(spark, "lesions")
    patients = read_clinic_table(spark, "patients")
    seed = read_clinic_table(spark, "seed_info").first()
    o, v, les, p = observations.alias("o"), visits.alias("v"), lesions.alias("l"), patients.alias("p")
    flat = (
        o.join(v, F.col("o.visit_id") == F.col("v.visit_id"))
        .join(les, F.col("o.lesion_id") == F.col("l.lesion_id"))
        .join(p, F.col("l.patient_id") == F.col("p.patient_id"))
    )
    stats = {
        "clinic_observations": observations.count(),
        "clinic_visits": visits.count(),
        "clinic_lesions": lesions.count(),
        "clinic_patients": patients.count(),
        "clinic_flat_rows": flat.count(),
        "clinic_visit_lesion_patient_mismatches": flat.filter(F.col("v.patient_id") != F.col("l.patient_id")).count(),
    }
    clinic = flat.select(
        F.col("o.observation_id").alias("observation_id"),
        F.col("o.isic_id").alias("isic_id"),
        F.col("o.lesion_id").alias("lesion_id"),
        F.col("l.patient_id").alias("patient_id"),
        F.col("o.visit_id").alias("visit_id"),
        F.col("v.visit_at").alias("visit_at"),
        F.col("v.visit_type").alias("visit_type"),
        F.col("o.observed_at").alias("observed_at"),
        F.col("o.diameter_mm").alias("diameter_mm"),
        F.col("o.itch").alias("itch"),
        F.col("o.bleeding").alias("bleeding"),
        F.col("o.changed_recently").alias("changed_recently"),
        F.col("l.body_site").alias("body_site"),
        F.col("l.first_seen_at").alias("lesion_first_seen_at"),
        F.col("p.sex").alias("patient_sex"),
        F.col("p.birth_year").alias("patient_birth_year"),
        F.col("p.fitzpatrick_skin_type").cast("int").alias("fitzpatrick_skin_type"),
        F.col("o.data_origin").alias("clinic_data_origin"),
        # the newest of the flattened source rows: no value in the row is newer than event_timestamp
        F.greatest("o.updated_at", "v.updated_at", "l.updated_at", "p.updated_at").alias("event_timestamp"),
    )
    source = (
        f"jdbc:postgresql://clinic-db/clinic schema clinic, seed {seed.seed} v{seed.seed_version}"
        f" input {seed.input_sha256[:16]}"
    )
    return clinic, stats, source


def build_joined(
    images: DataFrame, dropped: DataFrame, clinic: DataFrame, bronze_ids: DataFrame
) -> tuple[DataFrame, dict]:
    c = clinic.select(
        F.col("isic_id").alias("c_isic_id"),
        F.col("lesion_id").alias("c_lesion_id"),
        F.col("patient_id").alias("c_patient_id"),
        "observation_id",
        "visit_id",
        "visit_at",
        "visit_type",
        "observed_at",
        "diameter_mm",
        "itch",
        "bleeding",
        "changed_recently",
        "fitzpatrick_skin_type",
        "patient_birth_year",
        "clinic_data_origin",
        F.col("event_timestamp").alias("clinic_event_timestamp"),
    )
    joined = images.join(c, images.isic_id == c.c_isic_id, "left")
    matched = joined.filter(F.col("c_isic_id").isNotNull())
    stats = {
        "image_clinical_rows": joined.count(),
        "matched": matched.count(),
        "images_without_observation": joined.filter(F.col("c_isic_id").isNull()).count(),
        "lesion_id_mismatches": matched.filter(~F.col("lesion_id").eqNullSafe(F.col("c_lesion_id"))).count(),
        "observations_on_dropped_duplicates": clinic.join(dropped.select("isic_id"), "isic_id", "left_semi").count(),
        "orphan_observations": clinic.join(bronze_ids, "isic_id", "left_anti").count(),
    }
    result = joined.select(
        "isic_id",
        "lesion_id",
        F.coalesce("patient_id", "c_patient_id").alias("patient_id"),
        "dataset_id",
        "age_approx",
        "sex",
        "anatom_site_general",
        "diagnosis_1",
        "diagnosis_ham7",
        "diagnosis_milk11",
        "is_malignant",
        "pixels_x",
        "pixels_y",
        F.col("c_isic_id").isNotNull().alias("has_clinic_observation"),
        "observation_id",
        "visit_id",
        "visit_at",
        "visit_type",
        "observed_at",
        "diameter_mm",
        "itch",
        "bleeding",
        "changed_recently",
        "fitzpatrick_skin_type",
        "patient_birth_year",
        "clinic_data_origin",
        F.col("event_timestamp").alias("isic_event_timestamp"),
        "clinic_event_timestamp",
        # greatest() skips NULLs: without an observation the row's time is the image's
        F.greatest("event_timestamp", "clinic_event_timestamp").alias("event_timestamp"),
    )
    return result, stats


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--reference", type=Path, default=Path("/opt/dataplatform/reference"))
    parser.add_argument("--reports", type=Path, default=Path("/reports"))
    parser.add_argument("--silver-namespace", default=NAMESPACE)
    parser.add_argument("--bronze-namespace", default=BRONZE_IMAGES.rsplit(".", 1)[0])
    parser.add_argument("--full", action="store_true", help="the full set's parameters (nullable diagnoses)")
    args = parser.parse_args()
    configure(args.silver_namespace, args.bronze_namespace, args.full)

    run_id = str(uuid.uuid4())
    run_at = datetime.now(UTC).replace(microsecond=0)
    spark = catalog_session("silver", [NAMESPACE, BRONZE_IMAGES])
    try:
        spark.sql(f"CREATE NAMESPACE IF NOT EXISTS {NAMESPACE}")
        for ddl in DDL.values():
            spark.sql(ddl)

        diagnosis_map = diagnosis_map_frame(spark, args.reference / "diagnosis_map.csv")
        images, dropped, dedup = build_images(spark, diagnosis_map, args.full)
        clinic, clinic_stats, clinic_source = build_clinic(spark)
        bronze_ids = spark.table(BRONZE_IMAGES).select("isic_id")
        joined, join_stats = build_joined(images, dropped, clinic, bronze_ids)

        counts = {**dedup, **clinic_stats, **join_stats}
        problems = reconcile(counts)
        if (
            dedup["dup_key_rows"]
            or dedup["lesion_id_disagreements_bronze"]
            or dedup["event_timestamp_disagreements_bronze"]
        ):
            problems.append("bronze key, lesion or event_timestamp disagreements")
        if clinic_stats["clinic_flat_rows"] != clinic_stats["clinic_observations"]:
            problems.append("clinic observations lost in the visit/lesion/patient join")
        if problems:
            print(json.dumps({"reconciliation": counts, "problems": problems}, indent=2))
            return 1

        bronze_lineage = lineage(spark, [BRONZE_METADATA, BRONZE_IMAGES])
        diagnosis_map = (
            f"reference/diagnosis_map.csv v{load_diagnosis_map(args.reference / 'diagnosis_map.csv')[0].map_version}"
        )

        def props(source: str) -> dict[str, str]:
            return {"job": "silver", "ingest-run-id": run_id, "source-tables": source}

        results = []
        writes = [
            (IMAGES, images, KEYS, props(f"{bronze_lineage},{diagnosis_map}")),
            (DUPLICATES, dropped, KEYS, props(bronze_lineage)),
            (CLINIC, clinic, ["observation_id"], props(clinic_source)),
        ]
        for table, frame, keys, properties in writes:
            frame = conform(spark, with_lineage(frame, run_id, run_at), table)
            results.append(upsert(spark, table, frame, keys, run_id, delete_missing=True, properties=properties))
        joined_props = props(lineage(spark, [IMAGES, CLINIC]))
        joined = conform(spark, with_lineage(joined, run_id, run_at), JOINED)
        results.append(upsert(spark, JOINED, joined, KEYS, run_id, delete_missing=True, properties=joined_props))

        summary = {
            "job": "silver",
            "run_id": run_id,
            "run_at": run_at.isoformat(),
            "dedup": {
                k: dedup[k]
                for k in (
                    "bronze_image_rows",
                    "dup_key_rows",
                    "dup_sha256_groups",
                    "dup_sha256_rows_dropped",
                    "silver_images",
                    "unmapped_diagnosis_rows",
                )
            },
            "full": args.full,
            "reconciliation": counts,
            "tables": results,
            "current_snapshots": {t: current_snapshot(spark, t) for t in DDL},
        }
        text = json.dumps(summary, indent=2, default=str)
        print(text)
        if args.reports.is_dir():
            (args.reports / "runs").mkdir(exist_ok=True)
            (args.reports / "runs" / f"silver-{run_at:%Y%m%dT%H%M%SZ}.json").write_text(text + "\n")
        return 0
    finally:
        spark.stop()


if __name__ == "__main__":
    sys.exit(main())
