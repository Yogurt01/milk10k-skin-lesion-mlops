"""Stream feature view: the lesion activity windows of stream.lesion-activity (docs/stream-design.md, section 7).

The freshen consumer pushes each window to both stores (PushMode.ONLINE_AND_OFFLINE). The push source's batch source
is an Iceberg table of the lake, lake.stream.lesion_activity (created by jobs/push_table.py), written by PyIceberg
without a JVM and read by Spark, Trino and Feast's retrievals. event_timestamp = window_end: a window's features hold
from its end. TTL 1 day: activity older than a day counts as missing.
"""

from datetime import timedelta

import lake_env
from entities import lesion
from feast import FeatureView, Field, PushSource
from feast.infra.data_sources.contrib.iceberg_catalog.iceberg_source import IcebergSource
from feast.types import Bool, Float64, Int64

PUSH_SOURCE = "lesion_activity_push"
PUSH_NAMESPACE, PUSH_TABLE = "stream", "lesion_activity"

lesion_activity_lake = IcebergSource(
    name="stream_lesion_activity",
    catalog_type="sql",
    catalog_name=lake_env.CATALOG,
    warehouse=lake_env.WAREHOUSE,
    namespace=PUSH_NAMESPACE,
    table=PUSH_TABLE,
    timestamp_field="event_timestamp",
    created_timestamp_column="ingested_at",
    description="lake.stream.lesion_activity (Iceberg, appended by the freshen consumer)",
)
lesion_activity_push = PushSource(name=PUSH_SOURCE, batch_source=lesion_activity_lake)

lesion_activity = FeatureView(
    name="lesion_activity",
    entities=[lesion],
    ttl=timedelta(days=1),
    schema=[
        *[Field(name=name, dtype=Int64) for name in ("n_examinations", "n_first_examinations", "n_reexaminations")],
        Field(name="max_diameter_mm", dtype=Float64),
        Field(name="any_bleeding", dtype=Bool),
    ],
    source=lesion_activity_push,
    online=True,
    description="Examinations of one lesion in the last closed event-time window (Flink)",
)
