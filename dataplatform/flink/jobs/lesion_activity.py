"""Table API job: examinations per lesion in event-time tumbling windows (docs/stream-design.md, section 7).

Input: the flattened CDC events of clinic.lesion_observations (first examinations `c`, re-examinations `u`; deletes are
skipped), event time observed_at, watermark = event time - WATERMARK. Output: one row per lesion and window with
window_start / window_end, the features, the lake convention columns (event_timestamp = window_end, ingested_at,
ingest_run_id, record_hash of the features), Avro through the registry, key lesion_id. Late events (their window has
fired) are dropped by the window operator and counted in Flink's numLateRecordsDropped metric. This output feeds the
Feast freshen job (feature view on entity lesion).

    flink run -d -pyfs jobs -py jobs/lesion_activity.py --window 5m --watermark 1m
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import OBSERVATION_COLUMNS, configure, create_sink, create_source, interval, parse_args  # noqa: E402
from pyflink.table import EnvironmentSettings, TableEnvironment  # noqa: E402

OUTPUT_COLUMNS = """
  lesion_id STRING NOT NULL, window_start TIMESTAMP(3), window_end TIMESTAMP(3),
  n_examinations BIGINT, n_first_examinations BIGINT, n_reexaminations BIGINT, max_diameter_mm DOUBLE,
  any_bleeding BOOLEAN, event_timestamp TIMESTAMP(3), ingested_at TIMESTAMP(3), ingest_run_id STRING,
  record_hash STRING"""


def window_query(source: str, window_ms: int, run_id: str) -> str:
    """The job's query over `source` (a table with OBSERVATION_COLUMNS and the rowtime event_ts)."""
    return f"""
        SELECT lesion_id, window_start, window_end, n_examinations, n_first_examinations, n_reexaminations,
               max_diameter_mm, any_bleeding, window_end AS event_timestamp,
               CAST(CURRENT_TIMESTAMP AS TIMESTAMP(3)) AS ingested_at, '{run_id}' AS ingest_run_id,
               SHA256(CONCAT_WS('|', CAST(n_examinations AS STRING), CAST(n_first_examinations AS STRING),
                      CAST(n_reexaminations AS STRING), CAST(max_diameter_mm AS STRING),
                      CASE WHEN any_bleeding THEN 'true' ELSE 'false' END)) AS record_hash
        FROM (
          SELECT lesion_id, window_start, window_end,
                 COUNT(*) AS n_examinations,
                 COUNT(*) FILTER (WHERE __op = 'c') AS n_first_examinations,
                 COUNT(*) FILTER (WHERE __op = 'u') AS n_reexaminations,
                 MAX(diameter_mm) AS max_diameter_mm,
                 MAX(CASE WHEN bleeding THEN 1 ELSE 0 END) = 1 AS any_bleeding
          FROM TABLE(TUMBLE(TABLE {source}, DESCRIPTOR(event_ts), {interval(window_ms)}))
          WHERE __op IN ('c', 'u', 'r')
          GROUP BY lesion_id, window_start, window_end
        )"""


def main() -> int:
    args = parse_args(
        __doc__.split("\n")[0],
        {
            "job": "lesion-activity",
            "source-topic": "cdc.clinic.lesion_observations",
            "output-topic": "stream.lesion-activity",
            "group-id": "flink-lesion-activity",
        },
    )
    t = TableEnvironment.create(EnvironmentSettings.in_streaming_mode())
    configure(t, args)
    create_source(t, "observations", OBSERVATION_COLUMNS, "observed_at", args, args.source_topic, args.group_id)
    create_sink(t, "lesion_activity", OUTPUT_COLUMNS, args, args.output_topic, key="lesion_id")
    result = t.execute_sql(f"INSERT INTO lesion_activity {window_query('observations', args.window_ms, args.run_id)}")
    print(
        f"submitted {args.run_id}: window {args.window}, watermark {args.watermark}, {args.source_topic} ->"
        f" {args.output_topic}",
        flush=True,
    )
    if args.bounded:
        result.wait()
        print("bounded run finished", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
