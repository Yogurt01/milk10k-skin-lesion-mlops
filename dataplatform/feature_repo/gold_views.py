"""Feature views over the gold tables (docs/batch-design.md, section 4), read in place through the lake catalog.

Gold is insert-only and versioned: event_timestamp is when a version became true, ingested_at breaks ties. TTL 0
(no limit): a version holds until the next one. The point-in-time join takes, per entity row, the latest version with
event_timestamp <= the row's time. Labels (gold.image_labels) are never a feature view: their rows are the entity
rows of a training set.
"""

from datetime import timedelta

from entities import image, lesion, patient
from feast import FeatureView, Field
from feast.infra.offline_stores.contrib.spark_offline_store.spark_source import SparkSource
from feast.types import Bool, Float64, Int32, Int64, String


def gold_source(table: str) -> SparkSource:
    return SparkSource(
        name=f"gold_{table}",
        table=f"lake.gold.{table}",
        timestamp_field="event_timestamp",
        created_timestamp_column="ingested_at",
        description=f"lake.gold.{table} (Iceberg, JDBC catalog)",
    )


def fields(dtype, *names: str) -> list[Field]:
    return [Field(name=name, dtype=dtype) for name in names]


STATS = ("mean_r", "mean_g", "mean_b", "std_r", "std_g", "std_b", "luminance_mean", "luminance_std",
         "saturation_mean", "sharpness", "dark_border_ratio")  # fmt: skip

image_features = FeatureView(
    name="image_features",
    entities=[image],
    ttl=timedelta(0),
    schema=[
        *fields(Int32, "age_approx", "pixels_x", "pixels_y", "fitzpatrick_skin_type", "days_since_lesion_first_seen"),
        *fields(String, "sex", "anatom_site_general"),
        *fields(Int64, "file_bytes"),
        *fields(Float64, "aspect_ratio", *STATS, "diameter_mm"),
        *fields(Bool, "has_clinic_observation", "itch", "bleeding", "changed_recently"),
    ],
    source=gold_source("image_features"),
    online=True,
    description="Metadata, image statistics and the clinic observation of one image",
)

lesion_features = FeatureView(
    name="lesion_features",
    entities=[lesion],
    ttl=timedelta(0),
    schema=[
        *fields(String, "site"),
        *fields(Int64, "n_images", "n_observations", "n_visits", "n_metadata_conflicts"),
        *fields(Float64, "max_diameter_mm", *(f"avg_{name}" for name in STATS)),
        *fields(Bool, "any_bleeding", "any_itch"),
        *fields(Int32, "days_followed"),
    ],
    source=gold_source("lesion_features"),
    online=True,
    description="Counts, clinic summary and mean image statistics of one lesion",
)

patient_features = FeatureView(
    name="patient_features",
    entities=[patient],
    ttl=timedelta(0),
    schema=[
        *fields(Int64, "n_lesions", "n_visits", "n_observations"),
        *fields(String, "sex"),
        *fields(Int32, "fitzpatrick_skin_type", "age_at_last_visit", "days_between_first_and_last_visit"),
    ],
    source=gold_source("patient_features"),
    online=True,
    description="SYNTHETIC clinic summary of one patient",
)
