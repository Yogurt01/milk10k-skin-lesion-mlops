"""Adapters for the ISIC sources: one per ISIC collection in the registry, plus `isic_other` for the rest.

An adapter reads the snapshot metadata (ISIC_metadata.parquet: the record of every image) and, for a collection,
its image list (isic_collections/collection_<id>.csv, fetched by ingest/fetch_collections.py). It writes rows of
the shared schema of bronze.source_images (docs/multi-source-design.md, section 3). The list's own attribution and
licence are kept next to the snapshot's, so a difference between the two is counted, not hidden.
"""

from __future__ import annotations

from dataclasses import dataclass

from pyspark.sql import DataFrame, SparkSession
from pyspark.sql import functions as F

from sources.registry import Source

ADAPTER = "isic_collection"
ISIC_ID = r"^ISIC_[0-9]{7}$"


def modality_column(column: str = "image_type"):
    """Spark twin of sources.common.modality (the tests compare both on every ISIC value)."""
    value = F.trim(F.coalesce(F.col(column), F.lit("")))
    return (
        F.when(value == "dermoscopic", "dermoscopic")
        .when(value.startswith("clinical"), "clinical")
        .when(value.startswith("TBP tile"), "tbp_tile")
        .when(value.startswith("RCM"), "rcm")
        .otherwise("unknown")
    )


def original_metadata(frame: DataFrame):
    """Every snapshot column as text, in a map (untouched values; NULL stays NULL)."""
    pairs = []
    for name in sorted(frame.columns):
        pairs += [F.lit(name), F.col(name).cast("string")]
    return F.create_map(*pairs)


def read_lists(spark: SparkSession, lists_uri: str, source: Source) -> DataFrame:
    """The image list of a source: the union of its collections' CSVs, one row per isic_id."""
    frames = [
        # multiLine: some ISIC fields (free-text notes) hold line breaks inside quotes; without it Spark splits them
        # into extra rows (2 in collection 390's list).
        spark.read.options(header=True, multiLine=True, escape='"')
        .csv(f"{lists_uri.rstrip('/')}/collection_{cid}.csv")
        .select(
            "isic_id",
            F.col("attribution").alias("list_attribution"),
            F.col("copyright_license").alias("list_licence"),
            F.lit(cid).alias("collection_id"),
        )
        for cid in source.collection_ids
    ]
    union = frames[0]
    for frame in frames[1:]:
        union = union.unionByName(frame)
    return union.groupBy("isic_id").agg(
        F.first("list_attribution").alias("list_attribution"),
        F.first("list_licence").alias("list_licence"),
        F.array_sort(F.collect_set("collection_id")).alias("collection_ids"),
    )


@dataclass
class IsicCollectionAdapter:
    """One ISIC source. `rest` builds isic_other: every snapshot image in no other source's list."""

    source: Source
    rest: bool = False

    @property
    def dataset(self) -> str:
        return self.source.dataset

    def members(self, spark: SparkSession, lists_uri: str, snapshot_ids: DataFrame, taken: DataFrame | None):
        if self.rest:
            members = snapshot_ids.join(taken, "isic_id", "left_anti") if taken is not None else snapshot_ids
            return members.select(
                "isic_id",
                F.lit(None).cast("string").alias("list_attribution"),
                F.lit(None).cast("string").alias("list_licence"),
                F.lit(None).cast("array<int>").alias("collection_ids"),
            )
        return read_lists(spark, lists_uri, self.source)

    def to_bronze(self, members: DataFrame, snapshot: DataFrame, objects: DataFrame | None) -> DataFrame:
        """Rows of the shared schema (without the lineage columns, which the job adds)."""
        rows = members.join(snapshot, "isic_id", "inner")
        if objects is not None:
            rows = rows.join(objects, "isic_id", "left")
        else:
            rows = rows.withColumns(
                {
                    "object_uri": F.lit(None).cast("string"),
                    "sha256": F.lit(None).cast("string"),
                    "bytes": F.lit(None).cast("bigint"),
                }
            )
        diagnosis = F.concat_ws(
            "|", *[F.coalesce(F.col(f"diagnosis_{i}").cast("string"), F.lit("")) for i in (1, 2, 3)]
        )
        return rows.select(
            F.lit(self.dataset).alias("dataset"),
            F.col("isic_id").alias("source_id"),
            F.concat(F.lit(self.dataset + ":"), F.col("isic_id")).alias("image_key"),
            "isic_id",
            F.col("lesion_id").cast("string").alias("lesion_id"),
            F.col("patient_id").cast("string").alias("patient_id"),
            F.col("copyright_license").cast("string").alias("licence"),
            F.lit("image").alias("licence_level"),
            F.col("attribution").cast("string").alias("attribution"),
            modality_column().alias("modality"),
            F.col("image_type").cast("string").alias("image_type_original"),
            diagnosis.alias("diagnosis_original"),
            "list_attribution",
            "list_licence",
            "collection_ids",
            F.col("_original").alias("original_metadata"),
            "object_uri",
            "sha256",
            "bytes",
            F.lit("isic_rest" if self.rest else ADAPTER).alias("adapter"),
            F.lit(self.source.adapter_version).alias("adapter_version"),
        )


def adapters(sources: list[Source]) -> list[IsicCollectionAdapter]:
    return [IsicCollectionAdapter(s, rest=(s.kind == "isic_rest")) for s in sources]
