"""DDL of the multi-source gold tables, shared by gold_sources.py (Spark image) and the Feast image.

`make feast-apply` creates the tables empty when they are missing (feature_repo/jobs/source_tables.py), because
`feast apply` validates every Spark source by reading its table: the feature views of feature_repo/source_views.py
must not break the apply of a lake that has not run the multi-source jobs yet.
"""

from __future__ import annotations

STATS = ("mean_r", "mean_g", "mean_b", "luminance_mean", "luminance_std", "saturation_mean", "sharpness",
         "dark_border_ratio")  # fmt: skip
PAIR_STATS = ("luminance_mean", "saturation_mean", "sharpness", "mean_r", "mean_g", "mean_b")
CONVENTION = "event_timestamp TIMESTAMP NOT NULL, record_hash STRING NOT NULL, ingested_at TIMESTAMP NOT NULL"
PROPS = "TBLPROPERTIES ('format-version' = '2', 'write.parquet.compression-codec' = 'zstd')"

COLUMNS = {
    "source_image_features": [
        "image_key STRING NOT NULL", "isic_id STRING", "dataset STRING", "modality STRING", "licence STRING",
        "age_approx INT", "sex STRING", "anatom_site_1 STRING", "fitzpatrick_skin_type INT", "tbp_tile_type STRING",
        "dermoscopic_type STRING", "n_sources INT", "on_shared_lesion BOOLEAN", "has_image_stats BOOLEAN",
        "file_bytes BIGINT", "aspect_ratio DOUBLE", *[f"{n} DOUBLE" for n in STATS],
        "lesion_id STRING", "object_uri STRING",
    ],
    "source_image_labels": [
        "image_key STRING NOT NULL", "isic_id STRING", "dataset STRING", "shared_class STRING", "label_level INT",
        "malignant BOOLEAN", "map_version STRING", "split_group STRING",
        "diagnosis_1 STRING", "diagnosis_2 STRING", "diagnosis_3 STRING", "diagnosis_confirm_type STRING",
        "isic2018_split STRING", "exact_duplicate BOOLEAN", "near_dup_min_distance INT",
        "near_dup_cross_source BOOLEAN",
    ],
    "lesion_pair_features": [
        "lesion_id STRING NOT NULL", "dataset STRING", "pair_rule STRING", "day_gap INT",
        *[f"{side}_{n} DOUBLE" for side in ("clinical", "dermoscopic", "delta") for n in PAIR_STATS],
        "clinical_isic_id STRING", "dermoscopic_isic_id STRING", "has_stats BOOLEAN",
    ],
}  # fmt: skip
# Role of each column for the users of the gold snapshot (written into the export manifest). The columns added for
# phase 3 (keys, provenance, original diagnoses, flags) are not in the Feast views. "not_a_feature": it can leak the
# label, the split or the source, or it is an acquisition proxy; "group": for grouped splits and duplicate hygiene.
ROLES = ("key", "feature", "label", "group", "provenance", "not_a_feature", "synthetic")
_CONVENTION_ROLES = {"event_timestamp": "provenance", "record_hash": "provenance", "ingested_at": "provenance"}
COLUMN_ROLES = {
    "source_image_features": {
        "image_key": "key", "isic_id": "key", "lesion_id": "key", "object_uri": "provenance",
        "dataset": "not_a_feature", "modality": "not_a_feature", "licence": "not_a_feature",
        "age_approx": "feature", "sex": "feature", "anatom_site_1": "feature", "fitzpatrick_skin_type": "feature",
        "tbp_tile_type": "not_a_feature", "dermoscopic_type": "not_a_feature", "n_sources": "not_a_feature",
        "on_shared_lesion": "not_a_feature", "has_image_stats": "provenance", "file_bytes": "not_a_feature",
        "aspect_ratio": "not_a_feature", **{n: "not_a_feature" for n in STATS}, **_CONVENTION_ROLES,
    },
    "source_image_labels": {
        "image_key": "key", "isic_id": "key", "dataset": "not_a_feature", "shared_class": "label",
        "label_level": "label", "malignant": "label", "map_version": "label", "split_group": "group",
        "diagnosis_1": "label", "diagnosis_2": "label", "diagnosis_3": "label",
        "diagnosis_confirm_type": "not_a_feature", "isic2018_split": "not_a_feature", "exact_duplicate": "group",
        "near_dup_min_distance": "group", "near_dup_cross_source": "group", **_CONVENTION_ROLES,
    },
    "lesion_pair_features": {
        "lesion_id": "key", "clinical_isic_id": "key", "dermoscopic_isic_id": "key", "dataset": "not_a_feature",
        "has_stats": "provenance",
        "pair_rule": "provenance", "day_gap": "not_a_feature",
        **{f"{side}_{n}": "not_a_feature" for side in ("clinical", "dermoscopic", "delta") for n in PAIR_STATS},
        **_CONVENTION_ROLES,
    },
}  # fmt: skip
COLUMN_NOTES = {
    "modality": "selects the image; not a model input",
    "anatom_site_1": "ISIC site names; the phase 1 model uses other names, a mapping is needed",
    "fitzpatrick_skin_type": "only where the source has it; none for milk10k (phase 1 takes it from the request)",
    "dataset": "the source: its class mix differs, so it can stand in for the label",
    "diagnosis_confirm_type": "a histopathology confirmation implies a suspicious lesion",
    "isic2018_split": "ISIC 2018 Task 3 test or validation id: for evaluation or exclusion only",
    "near_dup_min_distance": "smallest dHash distance to another image within the dedup threshold, else empty",
    "file_bytes": "acquisition proxy",
    "aspect_ratio": "acquisition proxy",
    "has_stats": "both images of the pair have statistics; the statistics columns are empty when false",
}
KEYS = {"source_image_features": ["image_key"], "source_image_labels": ["image_key"],
        "lesion_pair_features": ["lesion_id", "clinical_isic_id"]}  # fmt: skip
# A lesion can have several pairs (11 isic_other lesions have 2 to 7), and a clinical image is in one pair only, so a
# pair row is keyed by (lesion_id, clinical_isic_id).
BUILD_TABLE = "build_entities"
KEY_SEPARATOR = "|"  # joins an entity's key columns into build_entities.entity_key; no ISIC or lesion id holds it


def build_ddl(namespace: str) -> str:
    """Append-only record of the entities each gold build produced, per table: the export keeps only the latest
    build's entities, so an entity that left silver is not exported while its history stays in the gold table. A
    build appends its keys only when the set differs from the table's latest build (fingerprint)."""
    return f"""CREATE TABLE IF NOT EXISTS {namespace}.{BUILD_TABLE} (
    build_id STRING NOT NULL, table_name STRING NOT NULL, entity_key STRING NOT NULL, fingerprint STRING NOT NULL,
    built_at TIMESTAMP NOT NULL
) USING iceberg {PROPS}"""


def ddl(namespace: str, name: str) -> str:
    columns = ",\n    ".join([*COLUMNS[name], CONVENTION])
    return f"CREATE TABLE IF NOT EXISTS {namespace}.{name} (\n    {columns}\n) USING iceberg {PROPS}"


def column_names(name: str) -> list[str]:
    return [c.split()[0] for c in COLUMNS[name]] + ["event_timestamp", "record_hash", "ingested_at"]


def missing_columns(name: str, existing: list[str]) -> list[str]:
    """`ALTER TABLE ... ADD COLUMN` clauses for the columns of COLUMNS[name] that an older table lacks."""
    have = {c.lower() for c in existing}
    return [c for c in COLUMNS[name] if c.split()[0].lower() not in have]


def roles(name: str) -> dict[str, str]:
    return {c: COLUMN_ROLES[name][c] for c in column_names(name)}
