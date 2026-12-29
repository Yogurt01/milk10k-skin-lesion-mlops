"""No leakage: the point-in-time join returns, per entity row, the latest version known at the row's time.

1. Fixture test, project pit_test (own registry project; its Valkey keys end with the project name) on throw-away
   tables in lake.feast_test: boundaries (1 µs before a version, at it, between, at the next one), the ingested_at
   tie-break, the TTL of a stream-like view, and a pushed row that later retrievals in the same process return.
   Everything is removed afterwards.
2. Lake test, project milk10k: 200 random entity rows over gold lesions with more than one version, compared with an
   independent Spark "as of" query on the same table; 0 mismatches expected.
3. Label check: a training set built from gold.image_labels gets no label column from a feature view.
"""

from __future__ import annotations

import random
from datetime import UTC, datetime, timedelta

import lake_env
import pandas as pd
import pytest
from conftest import REPO
from feast import Entity, FeatureStore, FeatureView, Field, PushSource
from feast.data_source import PushMode
from feast.infra.data_sources.contrib.iceberg_catalog.iceberg_source import IcebergSource
from feast.infra.offline_stores.contrib.spark_offline_store.spark import (
    get_spark_session_or_start_new_with_repoconfig,
)
from feast.infra.offline_stores.contrib.spark_offline_store.spark_source import SparkSource
from feast.types import Float64, Int64
from feast.value_type import ValueType

PROJECT, NS = "pit_test", "lake.feast_test"
T0, T1, T2 = datetime(2023, 12, 1, tzinfo=UTC), datetime(2024, 1, 1, tzinfo=UTC), datetime(2024, 3, 1, tzinfo=UTC)
T3, T4 = datetime(2024, 5, 1, tzinfo=UTC), datetime(2024, 7, 1, tzinfo=UTC)
US, SEC, DAY = timedelta(microseconds=1), timedelta(seconds=1), timedelta(days=1)
L1, L2, L3 = "IL_T000001", "IL_T000002", "IL_T000003"


def drop_test_project(store) -> None:
    """Remove project pit_test from the registry. Feast's SqlRegistry.delete_project leaves the project's rows in
    feature_view_version_history (Feast 0.69.0), and a second apply of the same views then fails on its primary key,
    so they are deleted here too; run before and after the tests, so an interrupted run leaves nothing behind."""
    from feast.errors import ProjectNotFoundException, ProjectObjectNotFoundException
    from feast.infra.registry.sql import feature_view_version_history as history
    from sqlalchemy import delete

    try:
        store.registry.delete_project(PROJECT, commit=True)
    except (ProjectNotFoundException, ProjectObjectNotFoundException):  # nothing left over
        pass
    with store.registry.write_engine.begin() as conn:
        conn.execute(delete(history).where(history.c.project_id == PROJECT))


@pytest.fixture(scope="module")
def fixture_store(tmp_path_factory):
    repo = tmp_path_factory.mktemp("repo")
    config = (REPO / "feature_store.yaml").read_text().replace("project: milk10k", f"project: {PROJECT}")
    (repo / "feature_store.yaml").write_text(config)
    lake_env.configure()
    drop_test_project(FeatureStore(repo_path=str(repo)))  # leftovers of an interrupted run
    store = FeatureStore(repo_path=str(repo))  # creating the store creates the project again
    spark = get_spark_session_or_start_new_with_repoconfig(store.config.offline_store)
    spark.sql(f"CREATE NAMESPACE IF NOT EXISTS {NS}")
    versions = [
        (L1, 1.0, T1, T1 + timedelta(hours=1)),
        (L1, 2.0, T2, T2 + timedelta(hours=1)),
        (L2, 5.0, T3, T3),
        (L2, 6.0, T3, T3 + SEC),  # same event time, later ingested_at: wins
    ]
    schema = "lesion_id string, v double, event_timestamp timestamp, ingested_at timestamp"
    spark.createDataFrame(versions, schema).writeTo(f"{NS}.versions").using("iceberg").createOrReplace()
    counts = "lesion_id string, n bigint, event_timestamp timestamp, ingested_at timestamp"
    spark.createDataFrame([(L3, 7, T4, T4)], counts).writeTo(f"{NS}.activity_batch").using("iceberg").createOrReplace()
    spark.createDataFrame([], schema).writeTo(f"{NS}.pushed").using("iceberg").createOrReplace()

    lesion = Entity(name="lesion", join_keys=["lesion_id"], value_type=ValueType.STRING)

    def spark_source(table):
        return SparkSource(name=f"t_{table}", table=f"{NS}.{table}", timestamp_field="event_timestamp",
                           created_timestamp_column="ingested_at")  # fmt: skip

    versions_view = FeatureView(name="versions", entities=[lesion], ttl=timedelta(0),
                                schema=[Field(name="v", dtype=Float64)], source=spark_source("versions"))  # fmt: skip
    ttl_view = FeatureView(name="ttl_view", entities=[lesion], ttl=DAY,
                           schema=[Field(name="n", dtype=Int64)], source=spark_source("activity_batch"))  # fmt: skip
    pushed_lake = IcebergSource(name="t_pushed", catalog_type="sql", catalog_name="lake", warehouse=lake_env.WAREHOUSE,
                                namespace="feast_test", table="pushed", timestamp_field="event_timestamp",
                                created_timestamp_column="ingested_at")  # fmt: skip
    push_source = PushSource(name="t_push", batch_source=pushed_lake)
    pushed_view = FeatureView(name="pushed_view", entities=[lesion], ttl=timedelta(0),
                              schema=[Field(name="v", dtype=Float64)], source=push_source)  # fmt: skip
    views = [versions_view, ttl_view, pushed_view]
    store.apply([lesion, push_source, *views])
    yield store, spark
    store._get_provider().teardown_infra(PROJECT, views, [lesion])
    drop_test_project(store)
    for table in ("versions", "activity_batch", "pushed"):
        spark.sql(f"DROP TABLE IF EXISTS {NS}.{table} PURGE")
    spark.sql(f"DROP NAMESPACE IF EXISTS {NS}")


CASES = [  # (case, lesion, time, expected v of versions, expected n of ttl_view)
    ("1 µs before the first version", L1, T1 - US, None, None),
    ("at the first version (inclusive)", L1, T1, 1.0, None),
    ("between the versions", L1, T1 + (T2 - T1) / 2, 1.0, None),
    ("1 µs before the second version", L1, T2 - US, 1.0, None),
    ("at the second version", L1, T2, 2.0, None),
    ("a year after", L1, T2 + 365 * DAY, 2.0, None),
    ("same event time: later ingested_at wins", L2, T3, 6.0, None),
    ("stream view, 1 s inside the TTL of 1 day", L3, T4 + DAY - SEC, None, 7),
    ("stream view, 1 s past the TTL", L3, T4 + DAY + SEC, None, None),
]


def _value(x):
    return None if pd.isna(x) else x


def test_fixture_point_in_time(fixture_store):
    store, _ = fixture_store
    entity_df = pd.DataFrame(
        [(i, lesion, pd.Timestamp(t)) for i, (_, lesion, t, _, _) in enumerate(CASES)],
        columns=["case_id", "lesion_id", "event_timestamp"],
    )
    result = store.get_historical_features(entity_df=entity_df, features=["versions:v", "ttl_view:n"]).to_df()
    result = result.set_index("case_id").sort_index()
    print("\ncase                                           lesion       v      n   expected")
    wrong = []
    for i, (case, lesion, _, v, n) in enumerate(CASES):
        got = (_value(result.loc[i, "v"]), _value(result.loc[i, "n"]))
        print(f"{case:<46} {lesion}  {str(got[0]):>5}  {str(got[1]):>5}   {(v, n)}")
        if got != (v, n):
            wrong.append(case)
    assert wrong == []


def test_push_then_retrieve_in_the_same_process(fixture_store):
    """A Spark session that read the push table before a push sees the pushed row in its next query (no stale cache)."""
    store, spark = fixture_store
    entity_df = pd.DataFrame({"lesion_id": [L1], "event_timestamp": [pd.Timestamp(T1 - US)]})
    assert spark.table(f"{NS}.pushed").count() == 0  # this session has read the table
    before = store.get_historical_features(entity_df=entity_df, features=["pushed_view:v"]).to_df()
    assert _value(before["v"].iloc[0]) is None
    pushed = pd.DataFrame({"lesion_id": [L1], "v": [0.0], "event_timestamp": [pd.Timestamp(T0)],
                           "ingested_at": [pd.Timestamp.now(tz="UTC")]})  # fmt: skip
    store.push("t_push", pushed, to=PushMode.ONLINE_AND_OFFLINE)
    after = store.get_historical_features(entity_df=entity_df, features=["pushed_view:v"]).to_df()
    online = store.get_online_features(features=["pushed_view:v"], entity_rows=[{"lesion_id": L1}]).to_dict()
    spark_rows = spark.table(f"{NS}.pushed").count()
    print(
        f"\npush (event time {T0.date()}): historical at {T1 - US} before push -> None, after push ->"
        f" {after['v'].iloc[0]}; online -> {online['v'][0]}; rows seen by the same Spark session: {spark_rows}"
    )
    assert after["v"].iloc[0] == 0.0
    assert online["v"] == [0.0]
    assert spark_rows == 1


KINDS = [
    "at a version",
    "1 µs before a version",
    "between two versions",
    "a day before the first",
    "a day after the last",
]
COLUMNS = ["max_diameter_mm", "n_observations", "n_visits", "days_followed"]


def test_lake_point_in_time_matches_an_independent_as_of_query():
    store = lake_env.store()
    spark = get_spark_session_or_start_new_with_repoconfig(store.config.offline_store)
    versions = spark.sql("""
        SELECT lesion_id, event_timestamp FROM lake.gold.lesion_features
        WHERE lesion_id IN (SELECT lesion_id FROM lake.gold.lesion_features GROUP BY lesion_id HAVING count(*) > 1)
        ORDER BY lesion_id, event_timestamp""").toPandas()
    by_lesion = {k: sorted(g["event_timestamp"]) for k, g in versions.groupby("lesion_id")}
    assert by_lesion, "no lesion has two gold versions yet: run the stream demo, then the orchestration demo"
    rng = random.Random(2026)
    rows, seen = [], set()
    while len(rows) < 200:
        lesion = rng.choice(sorted(by_lesion))
        times = [pd.Timestamp(t).tz_localize("UTC") if pd.Timestamp(t).tzinfo is None else pd.Timestamp(t)
                 for t in by_lesion[lesion]]  # fmt: skip
        kind = rng.choice(KINDS)
        k = rng.randrange(len(times))
        t = {
            "at a version": times[k],
            "1 µs before a version": times[k] - pd.Timedelta(microseconds=1),
            "between two versions": times[0] + (times[-1] - times[0]) / 2,
            "a day before the first": times[0] - pd.Timedelta(days=1),
            "a day after the last": times[-1] + pd.Timedelta(days=1),
        }[kind]
        if (lesion, t) not in seen:
            seen.add((lesion, t))
            rows.append((len(rows), lesion, t, kind))
    entity_df = pd.DataFrame(rows, columns=["row_id", "lesion_id", "event_timestamp", "kind"])
    feast = (
        store.get_historical_features(
            entity_df=entity_df[["row_id", "lesion_id", "event_timestamp"]],
            features=[f"lesion_features:{c}" for c in COLUMNS],
        )
        .to_df()
        .set_index("row_id")
    )

    spark.createDataFrame(entity_df[["row_id", "lesion_id", "event_timestamp"]]).createOrReplaceTempView("pit_rows")
    expected = (
        spark.sql(f"""
        SELECT r.row_id, {", ".join(f"g.{c}" for c in COLUMNS)} FROM pit_rows r LEFT JOIN (
          SELECT r.row_id AS rid, g.*, row_number() OVER (PARTITION BY r.row_id
                 ORDER BY g.event_timestamp DESC, g.ingested_at DESC) AS rn
          FROM pit_rows r JOIN lake.gold.lesion_features g
            ON g.lesion_id = r.lesion_id AND g.event_timestamp <= r.event_timestamp) g
        ON g.rid = r.row_id AND g.rn = 1""")
        .toPandas()
        .set_index("row_id")
    )

    mismatches = 0
    for row_id in entity_df["row_id"]:
        got = [_value(feast.loc[row_id, c]) for c in COLUMNS]
        want = [_value(expected.loc[row_id, c]) for c in COLUMNS]
        got = [float(x) if x is not None else None for x in got]
        want = [float(x) if x is not None else None for x in want]
        mismatches += got != want
    counts = entity_df["kind"].value_counts().to_dict()
    nulls = int(expected[COLUMNS[0]].isna().sum())
    print(
        f"\nlake test: {len(entity_df)} entity rows over {entity_df['lesion_id'].nunique()} lesions with more than"
        f" one version; {counts}; expected null (before the first version): {nulls}; mismatches: {mismatches}"
    )
    assert len(feast) == len(entity_df) == 200
    assert mismatches == 0


def test_training_set_from_labels_has_no_label_from_a_feature_view():
    store = lake_env.store()
    spark = get_spark_session_or_start_new_with_repoconfig(store.config.offline_store)
    labels = spark.sql("""SELECT isic_id, event_timestamp, diagnosis_1, is_malignant FROM lake.gold.image_labels
                          ORDER BY isic_id LIMIT 200""").toPandas()  # fmt: skip
    view = store.get_feature_view("image_features")
    training = store.get_historical_features(
        entity_df=labels, features=[f"image_features:{f.name}" for f in view.features], full_feature_names=True
    ).to_df()
    feature_columns = sorted(set(training.columns) - set(labels.columns))
    print(f"\ntraining set: {len(training)} rows, {len(feature_columns)} feature columns, labels only from"
          f" gold.image_labels: {sorted(set(labels.columns) - {'isic_id', 'event_timestamp'})}")  # fmt: skip
    assert len(training) == 200
    assert all(c.startswith("image_features__") for c in feature_columns)
    assert not [c for c in feature_columns if "diagnos" in c or "malignant" in c]
