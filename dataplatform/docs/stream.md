# Stream: CDC, Kafka and Flink

clinic-db changes become an append-only event stream. Debezium reads them through logical replication and flattens them (`ExtractNewRecordState`). The events go to Kafka as Avro, with the schemas in Apicurio Registry (rule BACKWARD). Two PyFlink jobs window them by event time: a Table API job keyed by lesion, and a DataStream API job keyed by patient with a side output for late events. Their outputs follow the lake convention (`window_start`, `window_end`, `event_timestamp`, `ingested_at`, `ingest_run_id`, `record_hash`) and feed the feature store. Design, decisions and measurements: [stream-design.md](stream-design.md).

**The events are synthetic.** A fixed-seed writer ([clinic/writer.py](../clinic/writer.py)) adds visits, re-examinations of existing lesions, first examinations of real sample images that had no observation, cancellations and deliberately late visits. CDC starts at the current WAL position: the seeded rows reach the lake through batch, not through a snapshot.

![Stream path: writer, clinic-db, Debezium, Kafka, the two Flink jobs, the freshen consumer and both stores](diagrams/stream-path.svg)

## Run it

Needs `env` and `fetch-sample` once ([quick start](../README.md#quick-start)). clinic-db uses `wal_level=logical` in every profile. Trino, Spark and MinIO stay off.

```bash
make -C dataplatform demo-stream    # connector, writer at 1 visit/s, both jobs with 1-minute windows, wait for windows
make -C dataplatform stop-stream    # writer, Flink cluster and jobs, Kafka, Connect, clinic-db (volumes are kept)
```

`demo-stream` runs, in order:

```bash
make -C dataplatform flink-image                    # only when missing: Flink 2.3.1 + PyFlink image (about 2 min)
make -C dataplatform up PROFILE=stream              # Kafka, registry (+ BACKWARD rule), Connect, clinic-db, Flink
make -C dataplatform clinic-seed                    # the synthetic seed; nothing to write when the batch demo ran
make -C dataplatform cdc-setup                      # publication, CDC role, grants, REPLICA IDENTITY FULL (idempotent)
make -C dataplatform cdc-register                   # create or update the Debezium connector
make -C dataplatform cdc-wait                       # until the connector and its task are RUNNING
make -C dataplatform writer RATE=1                  # continuous writer in the background (SEED=2026 by default)
make -C dataplatform flink-submit-table WINDOW=1m       # Table API job -> stream.lesion-activity
make -C dataplatform flink-submit-datastream WINDOW=1m  # DataStream job -> stream.patient-visits, stream.late-events
make -C dataplatform flink-jobs                     # both RUNNING; Flink UI: http://127.0.0.1:18314
make -C dataplatform topic-wait TOPIC=stream.lesion-activity AFTER=<records before>   # until new windows arrive
make -C dataplatform kafka-tail TOPIC=stream.lesion-activity N=3   # decoded window output
```

`stop-stream` is `down PROFILE=stream`, which also stops the background writer (profile `stream-jobs`). The Flink jobs stop with the cluster, without a savepoint. A job resubmitted under the same consumer group continues from the group's committed offsets.

Windows default to 5 min with a 1 min watermark delay (`WINDOW=5m WATERMARK=1m`); `WINDOW=1m` is the demo setting, which gives the first windows about 2 min after the events. Fresh-clone times: [docs index](README.md#fresh-clone-run).

The writer changes clinic-db for good: after a stream run, batch counts differ from the batch evidence. `make -C dataplatform clinic-reseed` truncates the clinic tables and reloads the seed. Run it with the connector removed (`cdc-reset`) or the stream stack down, otherwise the reload becomes a burst of change events.

## Targets

With the stream stack up:

| Target | What it does |
|---|---|
| `wal-check` | `wal_level`, slot settings, published tables with their replica identity, slots with retained WAL, the CDC role's attributes and grants |
| `cdc-status`, `cdc-config`, `cdc-reset` | connector and task state / the config (shows only `${env:...}` placeholders, never the password) / stop and remove the connector, its offsets and the slot |
| `writer-run STEPS=60` | the writer in the foreground for a fixed number of visits, then its summary (steps/s, totals, plan hash) |
| `kafka-topics` | topics with partitions, retention and cleanup policy |
| `kafka-tail TOPIC= N= OP=` | the last N records of a topic, decoded through the registry (partition, offset, schema id, key, value); `OP=c`, `u` or `d` keeps only CDC events of that kind |
| `registry-subjects`, `registry-reject-demo`, `registry-restart-check` | subjects, versions and the rule / an incompatible schema is refused with HTTP 409 / restart the registry and decode old records again |
| `flink-metrics` | running jobs: records in and out per vertex, late records dropped by the Table API job's window. The JobManager collects metrics only when asked, so the first call after the jobs start can find none: the command asks again for up to 30 s and prints "no metrics yet" rather than a zero it did not read |
| `stream-replay-test` | the out-of-order replay through both jobs (bounded, on the session cluster), compared with the reference model; exit 0 = pass |
| `test-flink` | PyFlink unit tests in the Flink test image (no services needed) |
| `stream-stats DURATION=120` | `docker stats` sample: peak memory per service and in total |
| `kafka-lag` | consumer lag of the Flink groups per partition |
| `writer-stop`, `writer-logs` | stop the background writer (it finishes the current visit and prints a summary) / its last lines |
| `flink-stop JOB=<job id>` | stop a job with a savepoint in the `flink-data` volume; resume with `flink-submit-table SAVEPOINT=<path>` (or `-datastream`) |

## Topics

| Topic | Partitions | Key | Content |
|---|---:|---|---|
| `cdc.clinic.visits`, `cdc.clinic.lesion_observations` | 3 | primary key | flattened change events: the row plus `__op` (c/u/d), `__source_ts_ms`, `__source_lsn`, `__deleted` |
| `stream.lesion-activity` | 3 | `lesion_id` | examinations per lesion and window (`n_examinations`, `n_first_examinations`, `n_reexaminations`, `max_diameter_mm`, `any_bleeding`) |
| `stream.patient-visits` | 3 | `patient_id` | visits per patient and window (`n_visits`, `n_cancelled`, `minutes_first_to_last`) |
| `stream.late-events` | 1 | none | visits that arrived after their window had fired (DataStream side output) |

All data topics are kept for 7 days or 512 MB per partition. The registry's own topics (`kafkasql-*`) are kept forever, because they are its storage. Consumer groups, lag and the other internal topics: [stream-design.md](stream-design.md) §5.

## Replay test

```bash
make -C dataplatform stream-replay-test     # stack up; about 50 s; prints MATCH per output and REPLAY TEST PASSED
```

It writes a fixed list of out-of-order events ([flink/tests/replay_events.json](../flink/tests/replay_events.json)) to 1-partition test topics. Then it runs both jobs bounded and compares every output window, and the late set, with the pure-Python reference model ([flink/jobs/window_model.py](../flink/jobs/window_model.py)).

**Lateness, live versus replay.** Both use the same rule: an event is late when its window has already closed under the watermark. The replay is exact, so its late set matches the model one to one. Live runs flag fewer events as late, for two reasons. The source watermark is the minimum over the 3 partitions. The DataStream job's Python window function also sees a new watermark only when a bundle of records is flushed. Live, an event that is clearly late (the writer's 10-minute-late visits) always reaches `stream.late-events` or `numLateRecordsDropped`, while one that is only seconds behind may still be counted in its window. Details: [stream-design.md](stream-design.md) §7.

## Screenshot commands

Use a clean shell prompt (no user, host or folder name in it), e.g. `PS1='$ '` in bash or `PROMPT='$ '` in zsh, and run the commands from the repository root, with the stream demo running.

| Screenshot | Command |
|---|---|
| Decoded CDC events (insert, update, delete) | `make -C dataplatform kafka-tail TOPIC=cdc.clinic.visits N=2 OP=c`, then `OP=d` (a cancelled visit with its full old row), and `make -C dataplatform kafka-tail TOPIC=cdc.clinic.lesion_observations N=2 OP=u` (re-examinations) |
| Consumer lag | `make -C dataplatform kafka-lag`; for growing lag, `make -C dataplatform flink-stop JOB=<Table API job id>`, wait 60 s, `kafka-lag` again, then `flink-submit-table WINDOW=1m SAVEPOINT=<path printed by flink-stop>` |
| Registry 409 | `make -C dataplatform registry-reject-demo` (the rule, `is_compatible: false`, the HTTP 409 message, versions unchanged) |
| Flink UI with both jobs running | <http://127.0.0.1:18314> → Jobs → Running Jobs; for one job, the job graph, and the window operator's Watermarks tab |
| Window output | `make -C dataplatform kafka-tail TOPIC=stream.lesion-activity N=3` and `TOPIC=stream.patient-visits N=3` (`window_start`, `window_end`, `event_timestamp`) |
| Late events (optional) | `make -C dataplatform kafka-tail TOPIC=stream.late-events N=3` and `make -C dataplatform flink-metrics` (late records dropped) |
| Replay test (optional) | `make -C dataplatform stream-replay-test` |

Before committing a screenshot, check it for user or host names, paths and credentials. `kafka-tail` and the Flink UI show container ids and Docker network addresses, which are not secrets.

## Evidence

| Item | Evidence |
|---|---|
| Logical replication, least-privilege role | `clinic-db/initdb/03-cdc.sh`; `make wal-check` (`wal_level logical`; role with `LOGIN REPLICATION`, no superuser; `SELECT` on the four tables only) |
| Batch unchanged after `wal_level=logical` | `clinic-check`: same counts and md5 values as in the batch evidence; `silver`: 10,013 / 9,810 / 9,812, as there |
| CDC events | inserts, updates and deletes decoded from the CDC topics; deletes needed `REPLICA IDENTITY FULL` (with DEFAULT, their non-key columns were placeholders) |
| Registry | 409 on an incompatible schema; old records still decode after a registry restart (KafkaSQL storage) |
| Lag | with the writer at 1 visit/s: lag 0-5; 17-26 per partition after a 60 s savepoint pause; drained within 30 s of resuming |
| Windows and late events | replay test passed (6/6 and 5/5 windows, late set `['7']`); live: both jobs RUNNING on the session cluster, late visits in `stream.late-events`, late observations counted by `numLateRecordsDropped` |
| Memory | peak 3.4-3.5 GiB in total with the writer and both jobs running (Flink TaskManager 1.2 GiB, Connect 0.9 GiB, Kafka 0.5 GiB) |
| Tests | `make -C dataplatform test` (host: writer, reference model), `make -C dataplatform test-flink` (PyFlink), `make -C dataplatform stream-replay-test` (stack up) |

## Screenshots

| What it shows | File |
|---|---|
| CDC insert: `cdc.clinic.visits` events with `__op=c`, decoded through the registry (schema id, key, row, `__source_ts_ms`, `__source_lsn`) | [stream-cdc-insert.png](images/stream-cdc-insert.png) |
| CDC update: `cdc.clinic.lesion_observations` re-examinations with `__op=u` (new values and `observed_at`) | [stream-cdc-update.png](images/stream-cdc-update.png) |
| CDC delete: cancelled visits with `__op=d` and `__deleted=true`, carrying the full old row (`REPLICA IDENTITY FULL`) | [stream-cdc-delete.png](images/stream-cdc-delete.png) |
| Registry: rule BACKWARD (global and subject), `is_compatible: false`, **HTTP 409** on register, versions `[1]` before and after | [stream-registry-409.png](images/stream-registry-409.png) |
| Consumer lag of both Flink groups per partition (`kafka-consumer-groups.sh --describe`) | [stream-kafka-lag.png](images/stream-kafka-lag.png) |
| Flink UI: both jobs RUNNING on the session cluster (2 of 4 slots used) | [stream-flink-jobs.png](images/stream-flink-jobs.png) |
| Flink UI: Table API job graph with the low watermark of the window operator (`GlobalWindowAggregate`) | [stream-flink-watermarks.png](images/stream-flink-watermarks.png) |
| Flink UI: the window operator's Watermarks tab, per-subtask watermark and its time | [stream-flink-watermarks-subtask.png](images/stream-flink-watermarks-subtask.png) |
| Window output of the Table API job: `stream.lesion-activity` with `window_start`, `window_end`, `event_timestamp`, `ingest_run_id`, `record_hash` | [stream-window-lesion.png](images/stream-window-lesion.png) |
| Window output of the DataStream job: `stream.patient-visits` | [stream-window-patient.png](images/stream-window-patient.png) |

