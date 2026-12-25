"""Training-set hash against the lake (make test-feast; features profile up, gold built).

A copy of 300 labels and their image_features rows goes to lake.lineage_test, with a throw-away Feast project
(lineage_test) whose view image_features reads the copy. Built twice: same snapshots, same hash. Then one new version
of one image's features is appended (same event time, later ingested_at, so it wins the point-in-time join): the
features snapshot and the hash change, the labels snapshot does not. The tables and the project are dropped after.
"""

from __future__ import annotations

from datetime import timedelta

import lake_env
import pytest
import training_set
from conftest import REPO
from feast import FeatureStore, FeatureView, Field
from feast.infra.offline_stores.contrib.spark_offline_store.spark import (
    get_spark_session_or_start_new_with_repoconfig,
)
from feast.infra.offline_stores.contrib.spark_offline_store.spark_source import SparkSource

PROJECT, NS = "lineage_test", "lake.lineage_test"


def drop_project(store) -> None:
    from feast.errors import ProjectNotFoundException, ProjectObjectNotFoundException
    from feast.infra.registry.sql import feature_view_version_history as history
    from sqlalchemy import delete

    try:
        store.registry.delete_project(PROJECT, commit=True)
    except (ProjectNotFoundException, ProjectObjectNotFoundException):
        pass
    with store.registry.write_engine.begin() as conn:  # rows delete_project leaves (see test_point_in_time.py)
        conn.execute(delete(history).where(history.c.project_id == PROJECT))


@pytest.fixture(scope="module")
def lineage_store(tmp_path_factory):
    repo = tmp_path_factory.mktemp("repo")
    config = (REPO / "feature_store.yaml").read_text().replace("project: milk10k", f"project: {PROJECT}")
    (repo / "feature_store.yaml").write_text(config)
    lake_env.configure()
    drop_project(FeatureStore(repo_path=str(repo)))
    store = FeatureStore(repo_path=str(repo))
    spark = get_spark_session_or_start_new_with_repoconfig(store.config.offline_store)
    spark.sparkContext.setLogLevel("ERROR")
    spark.sql(f"CREATE NAMESPACE IF NOT EXISTS {NS}")
    spark.sql(f"""CREATE OR REPLACE TABLE {NS}.image_labels USING iceberg AS
                  SELECT * FROM lake.gold.image_labels ORDER BY isic_id LIMIT 300""")
    spark.sql(f"""CREATE OR REPLACE TABLE {NS}.image_features USING iceberg AS
                  SELECT f.* FROM lake.gold.image_features f
                  WHERE f.isic_id IN (SELECT isic_id FROM {NS}.image_labels)""")
    gold = lake_env.store().get_feature_view("image_features")
    source = SparkSource(name="t_image_features", table=f"{NS}.image_features", timestamp_field="event_timestamp",
                         created_timestamp_column="ingested_at")  # fmt: skip
    from entities import image

    # The declared feature order (gold.features). FeatureView.schema comes back in a different order in each process,
    # and the column order is part of the hash.
    schema = [Field(name=f.name, dtype=f.dtype) for f in gold.features]
    view = FeatureView(name="image_features", entities=[image], ttl=timedelta(0), schema=schema, source=source)
    store.apply([image, view])
    yield store, spark
    drop_project(store)
    for table in ("image_labels", "image_features"):
        spark.sql(f"DROP TABLE IF EXISTS {NS}.{table} PURGE")
    spark.sql(f"DROP NAMESPACE IF EXISTS {NS}")


def build(store, spark):
    return training_set.build(store, spark, lake_env.catalog(), labels_table="lineage_test.image_labels")


def test_same_snapshots_same_hash_and_a_changed_input_changes_it(lineage_store):
    store, spark = lineage_store
    frame, columns, first = build(store, spark)
    _, _, second = build(store, spark)
    assert len(frame) == first["rows"] == 300 and len(columns) == 4 + len(
        store.get_feature_view("image_features").features
    )
    assert first["inputs"] == second["inputs"]
    assert second["content_sha256"] == first["content_sha256"]

    # One new version of one image: same event time, later ingested_at, sharpness + 1.
    from pyspark.sql import functions as F

    row = spark.table(f"{NS}.image_features").orderBy("isic_id", F.col("event_timestamp").desc()).limit(1)
    row = row.withColumn("sharpness", F.col("sharpness") + 1.0)
    row = row.withColumn("ingested_at", F.col("ingested_at") + F.expr("INTERVAL 1 SECOND"))
    row.writeTo(f"{NS}.image_features").append()
    _, _, changed = build(store, spark)
    print(f"\nhash {first['content_sha256'][:16]} (twice) -> {changed['content_sha256'][:16]} after one changed"
          f" feature value; features snapshot {first['inputs']['features']['snapshot_id']} ->"
          f" {changed['inputs']['features']['snapshot_id']}")  # fmt: skip
    assert changed["content_sha256"] != first["content_sha256"]
    assert changed["inputs"]["labels"] == first["inputs"]["labels"]
    assert changed["inputs"]["features"]["snapshot_id"] != first["inputs"]["features"]["snapshot_id"]
    assert changed["rows"] == first["rows"]  # a new version, not a new row
