"""Feature views over the multi-source gold tables (docs/multi-source-design.md, section 8).

Entity source_image (join key image_key = <dataset>:<isic_id>) for the shared per-image features; the existing
entity lesion for the clinical-dermoscopic pair features of a lesion. Labels (gold.source_image_labels) are never a
feature view. The views of gold_views.py and stream_views.py do not change.
"""

from datetime import timedelta

from entities import lesion, source_image
from feast import FeatureView
from feast.infra.offline_stores.contrib.spark_offline_store.spark_source import SparkSource
from feast.types import Bool, Float64, Int32, Int64, String
from gold_views import fields

STATS = ("mean_r", "mean_g", "mean_b", "luminance_mean", "luminance_std", "saturation_mean", "sharpness",
         "dark_border_ratio")  # fmt: skip
PAIR_STATS = ("luminance_mean", "saturation_mean", "sharpness", "mean_r", "mean_g", "mean_b")


def source(table: str) -> SparkSource:
    return SparkSource(
        name=f"gold_{table}",
        table=f"lake.gold.{table}",
        timestamp_field="event_timestamp",
        created_timestamp_column="ingested_at",
        description=f"lake.gold.{table} (Iceberg, JDBC catalog; multi-source)",
    )


source_image_features = FeatureView(
    name="source_image_features",
    entities=[source_image],
    ttl=timedelta(0),
    schema=[
        *fields(String, "dataset", "modality", "licence", "sex", "anatom_site_1", "tbp_tile_type", "dermoscopic_type"),
        *fields(Int32, "age_approx", "fitzpatrick_skin_type", "n_sources"),
        *fields(Bool, "on_shared_lesion", "has_image_stats"),
        *fields(Int64, "file_bytes"),
        *fields(Float64, "aspect_ratio", *STATS),
    ],
    source=source("source_image_features"),
    # Offline only: a training-set view (get_historical_features). 581,002 entities with these features would
    # need about 400 MB in Valkey, whose local limit is 192 MB (noeviction).
    online=False,
    description="Shared per-image features of every source: source, modality, licence, metadata, image statistics",
)

lesion_pair_features = FeatureView(
    name="lesion_pair_features",
    entities=[lesion],
    ttl=timedelta(0),
    schema=[
        *fields(String, "dataset", "pair_rule"),
        *fields(Int32, "day_gap"),
        *fields(Float64, *[f"{side}_{n}" for side in ("clinical", "dermoscopic", "delta") for n in PAIR_STATS]),
    ],
    source=source("lesion_pair_features"),
    online=True,
    description="Clinical and dermoscopic image statistics of a lesion's pair and their difference (MILK10k)",
)
