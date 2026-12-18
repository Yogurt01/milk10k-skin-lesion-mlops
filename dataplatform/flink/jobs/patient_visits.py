"""DataStream API job: visits per patient in event-time tumbling windows, late visits to a side output.

Input: the flattened CDC events of clinic.visits (new visits `c`, cancelled visits `d`: inserted, then deleted; with
REPLICA IDENTITY FULL a delete carries the visit's patient and time), read through a Table source (registry-aware
Avro) and turned into a DataStream with its rowtime and watermarks (to_data_stream). The windowing is DataStream API:
key_by(patient_id), TumblingEventTimeWindows, a Python ProcessWindowFunction (window_model.patient_features), and
side_output_late_data for visits whose window has fired. Both streams go back to Table sinks (Avro through the
registry): stream.patient-visits (key patient_id, lake convention columns) and stream.late-events.

    flink run -d -pyfs jobs -py jobs/patient_visits.py --window 5m --watermark 1m
"""

from __future__ import annotations

import sys
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import VISIT_COLUMNS, configure, create_sink, create_source, parse_args  # noqa: E402
from pyflink.common import Row, Types  # noqa: E402
from pyflink.common.time import Time  # noqa: E402
from pyflink.datastream import OutputTag, StreamExecutionEnvironment  # noqa: E402
from pyflink.datastream.functions import ProcessWindowFunction  # noqa: E402
from pyflink.datastream.window import TumblingEventTimeWindows  # noqa: E402
from pyflink.table import StreamTableEnvironment  # noqa: E402
from window_model import patient_features, record_hash  # noqa: E402

WINDOW_FIELDS = [
    "patient_id",
    "window_start_ms",
    "window_end_ms",
    "n_visits",
    "n_cancelled",
    "minutes_first_to_last",
    "ingested_ms",
    "record_hash",
]
WINDOW_TYPES = [
    Types.STRING(),
    Types.LONG(),
    Types.LONG(),
    Types.LONG(),
    Types.LONG(),
    Types.DOUBLE(),
    Types.LONG(),
    Types.STRING(),
]
LATE_FIELDS = ["source_topic", "record_key", "entity_id", "op", "event_ms", "source_ts_ms", "job"]
LATE_TYPES = [
    Types.STRING(),
    Types.STRING(),
    Types.STRING(),
    Types.STRING(),
    Types.LONG(),
    Types.LONG(),
    Types.STRING(),
]

OUTPUT_COLUMNS = """
  patient_id STRING NOT NULL, window_start TIMESTAMP(3), window_end TIMESTAMP(3), n_visits BIGINT, n_cancelled BIGINT,
  minutes_first_to_last DOUBLE, event_timestamp TIMESTAMP(3), ingested_at TIMESTAMP(3), ingest_run_id STRING,
  record_hash STRING"""
LATE_COLUMNS = """
  source_topic STRING, record_key STRING, entity_id STRING, op STRING, event_timestamp TIMESTAMP(3),
  source_ts_ms BIGINT, job STRING, detected_at TIMESTAMP(3)"""


def epoch_ms(instant) -> int:
    return instant.seconds * 1000 + instant.nanos // 1_000_000


class PatientVisits(ProcessWindowFunction):
    """One output row per patient and window (features from window_model.patient_features)."""

    def process(self, key, context, elements):
        events = [{"__op": e.op, "event_ms": epoch_ms(e.event_ts)} for e in elements]
        f = patient_features(events)
        window = context.window()
        yield Row(
            key,
            window.start,
            window.end,
            f["n_visits"],
            f["n_cancelled"],
            f["minutes_first_to_last"],
            int(datetime.now(UTC).timestamp() * 1000),
            record_hash(f["n_visits"], f["n_cancelled"], f["minutes_first_to_last"]),
        )


def main() -> int:
    args = parse_args(
        __doc__.split("\n")[0],
        {
            "job": "patient-visits",
            "source-topic": "cdc.clinic.visits",
            "output-topic": "stream.patient-visits",
            "late-topic": "stream.late-events",
            "group-id": "flink-patient-visits",
        },
    )
    env = StreamExecutionEnvironment.get_execution_environment()
    t = StreamTableEnvironment.create(env)
    configure(t, args)
    if args.bounded:
        env.set_parallelism(1)
        # one record per Python bundle: the window operator sees each watermark before the next record (a late
        # record in the same bundle as the watermark that closed its window would be counted otherwise)
        t.get_config().set("python.fn-execution.bundle.size", "1")
    create_source(t, "visits", VISIT_COLUMNS, "visit_at", args, args.source_topic, args.group_id)
    create_sink(t, "patient_visits", OUTPUT_COLUMNS, args, args.output_topic, key="patient_id")
    create_sink(t, "late_events", LATE_COLUMNS, args, args.late_topic, key=None)

    # PyFlink's Row refuses attribute names that start with "_" (AttributeError), so Debezium's __op and
    # __source_ts_ms are renamed before the rows reach Python
    visits = t.to_data_stream(
        t.sql_query("SELECT visit_id, patient_id, __op AS op, __source_ts_ms AS source_ts_ms, event_ts FROM visits")
    )
    late = OutputTag("late-visits", visits.get_type())
    windows = (
        visits.key_by(lambda v: v.patient_id, key_type=Types.STRING())
        .window(TumblingEventTimeWindows.of(Time.milliseconds(args.window_ms)))
        .side_output_late_data(late)
        .process(PatientVisits(), Types.ROW_NAMED(WINDOW_FIELDS, WINDOW_TYPES))
    )
    source_topic, job = args.source_topic, args.job
    late_rows = windows.get_side_output(late).map(
        lambda v: Row(source_topic, str(v.visit_id), v.patient_id, v.op, epoch_ms(v.event_ts), v.source_ts_ms, job),
        Types.ROW_NAMED(LATE_FIELDS, LATE_TYPES),
    )
    t.create_temporary_view("visit_windows", t.from_data_stream(windows))
    t.create_temporary_view("late_visits", t.from_data_stream(late_rows))
    statements = t.create_statement_set()
    statements.add_insert_sql(f"""
        INSERT INTO patient_visits
        SELECT patient_id, CAST(TO_TIMESTAMP_LTZ(window_start_ms, 3) AS TIMESTAMP(3)),
               CAST(TO_TIMESTAMP_LTZ(window_end_ms, 3) AS TIMESTAMP(3)), n_visits, n_cancelled, minutes_first_to_last,
               CAST(TO_TIMESTAMP_LTZ(window_end_ms, 3) AS TIMESTAMP(3)) AS event_timestamp,
               CAST(TO_TIMESTAMP_LTZ(ingested_ms, 3) AS TIMESTAMP(3)), '{args.run_id}', record_hash
        FROM visit_windows""")
    statements.add_insert_sql("""
        INSERT INTO late_events
        SELECT source_topic, record_key, entity_id, op, CAST(TO_TIMESTAMP_LTZ(event_ms, 3) AS TIMESTAMP(3)),
               source_ts_ms, job, CAST(CURRENT_TIMESTAMP AS TIMESTAMP(3))
        FROM late_visits""")
    result = statements.execute()
    print(
        f"submitted {args.run_id}: window {args.window}, watermark {args.watermark}, {args.source_topic} ->"
        f" {args.output_topic}, late -> {args.late_topic}",
        flush=True,
    )
    if args.bounded:
        result.wait()
        print("bounded run finished", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
