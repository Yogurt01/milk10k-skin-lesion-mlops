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
    ],
    "source_image_labels": [
        "image_key STRING NOT NULL", "isic_id STRING", "dataset STRING", "shared_class STRING", "label_level INT",
        "malignant BOOLEAN", "map_version STRING", "split_group STRING",
    ],
    "lesion_pair_features": [
        "lesion_id STRING NOT NULL", "dataset STRING", "pair_rule STRING", "day_gap INT",
        *[f"{side}_{n} DOUBLE" for side in ("clinical", "dermoscopic", "delta") for n in PAIR_STATS],
    ],
}  # fmt: skip
KEYS = {"source_image_features": ["image_key"], "source_image_labels": ["image_key"],
        "lesion_pair_features": ["lesion_id"]}  # fmt: skip


def ddl(namespace: str, name: str) -> str:
    columns = ",\n    ".join([*COLUMNS[name], CONVENTION])
    return f"CREATE TABLE IF NOT EXISTS {namespace}.{name} (\n    {columns}\n) USING iceberg {PROPS}"


def column_names(name: str) -> list[str]:
    return [c.split()[0] for c in COLUMNS[name]] + ["event_timestamp", "record_hash", "ingested_at"]
