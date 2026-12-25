# Stream stage design: CDC + Kafka + Flink

Status: **built (Part B, 2026-12-19)**. The design was reviewed in Part A (2026-12-17). The owner's decisions are in §1, and each section describes what runs now. Versions and sources: [versions.md](versions.md), section "Stream stage". Ports: [ports.md](ports.md). This builds on [lake-design.md](lake-design.md) (convention columns, entity keys) and [batch-design.md](batch-design.md) §2 (clinic-db). How to run it: [README](../README.md), section "Stream stage".

```
clinic-db (PostgreSQL 18.7, wal_level=logical)          clinic-writer (seeded visits, re-examinations, late events)
   │ publication clinic_cdc, slot clinic_cdc_slot  ◄──────────┘
   ▼
Debezium Connect 3.7.1 ──Avro (Apicurio converter, Confluent wire format)──► Kafka 4.4.0 (KRaft)
   │ ExtractNewRecordState (flat events)  │ subjects <topic>-key / -value       cdc.clinic.<table>
   ▼                                      ▼                                       │
Apicurio Registry 3.4.1 (KafkaSQL, BACKWARD) ◄── Flink 2.3.1 session cluster (PyFlink, Python 3.12)
                                          ├─ Table API job   → stream.lesion-activity   (→ Feast freshen, S6)
                                          └─ DataStream job  → stream.patient-visits, stream.late-events
```

## 1. Decisions

The owner decided these on 2026-12-19, in the Part B brief. The "As built" column records what was needed.

| # | Topic | Decision | As built |
|---|---|---|---|
| 1 | Registry | Apicurio 3.4.1 with storage that survives restarts. Compatibility BACKWARD is set by an init step. | **KafkaSQL** storage on the stage's Kafka (§6). The one-shot `registry-init` sets the global rule to BACKWARD. Restart proof: after `docker compose restart schema-registry`, the subjects, ids and rule are still there, and the old CDC records still decode (§6). |
| 2 | Kafka UI | none. Evidence comes from the CLI and the Flink UI. | none (port 18311 stays reserved). |
| 3 | `lesion_observations.isic_id` | stays `NOT NULL`. The writer creates observations only for real images and re-examines existing ones. The batch schema and GX checks do not change. | The writer's first examinations use the sample images that have no observation yet (196 at the start of the last run). Everything else is re-examinations (UPDATE) and new visits (§3). The batch JDBC re-read after the change gave the same counts and hashes (§2). |
| 4 | CDC envelope | Flattened, append-only events first. If updates or deletes are wrong, add `REPLICA IDENTITY FULL` and keep the flattening. | **FULL was needed, for deletes.** With DEFAULT, a flattened delete carries only the key: `patient_id ""` and `visit_at 1970-01-01T00:00:00Z` (placeholders for NOT NULL columns). Updates were complete with DEFAULT. All four tables now use FULL (§2). |
| 5 | Checkpoints | local volume now, object storage in the GKE stage. | `file:///flink-data/checkpoints` and `/savepoints` on the `flink-data` volume (§9). |
| 6 | Snapshot | CDC starts from now, with no initial snapshot. | `snapshot.mode=no_data`. The 9,812 seeded observations reach the lake through batch only (§2). |
| 7 | Windows | default 5 min with a 1 min watermark delay, configurable; 1 min for the demo video. | `WINDOW ?= 5m`, `WATERMARK ?= 1m` (make variables, passed as `--window/--watermark`). Demo: `WINDOW=1m` (§7). |
| 8 | `wal_level` | logical in every profile; re-run the batch JDBC read once. | One clinic-db service for all profiles. The re-check gave the same counts and md5 values as S2 (§2). |

Other choices made while building: Debezium's event time is the **source column** (§4), not `ts_ms`. The Table API job drops late events and counts them; the DataStream job sends them to a side output (§7). Sinks are at-least-once (§9).

## 2. clinic-db CDC setup (P2-STR-01)

**Server settings**, on the one clinic-db service used by the `batch` and `stream` profiles: `wal_level=logical`, `max_replication_slots=4`, `max_wal_senders=4`, `max_slot_wal_keep_size=1GB`. The last one means a stopped connector cannot fill the disk: PostgreSQL invalidates the slot instead, and `make cdc-reset` drops it so that the next `cdc-register` creates a new one. `make wal-check` (`clinic-db/cdc-check.sql`) shows the settings, the publication's tables with their replica identity, the slots with their retained WAL, and the CDC role's attributes and grants.

**Objects** come from `clinic-db/initdb/03-cdc.sh`, an idempotent script. It runs as an init script on a new volume and through `make cdc-setup` on an existing one. It reads the role name and password from the container environment with psql `\getenv`, so no secret appears on a command line or in a committed file.

| Object | Definition |
|---|---|
| Publication | `clinic_cdc FOR TABLE clinic.patients, clinic.lesions, clinic.visits, clinic.lesion_observations` (not `seed_info`), created by the schema owner. The connector runs with `publication.autocreate.mode=disabled`, so it needs neither `CREATE` nor table ownership. |
| Replication slot | `clinic_cdc_slot` (pgoutput), created by the connector at first start. |
| CDC role | `CLINIC_CDC_USER` / `CLINIC_CDC_PASSWORD` (in `.env`; `.env.example` has the names with empty values). Attributes `LOGIN REPLICATION NOSUPERUSER NOCREATEDB NOCREATEROLE`. Grants: `CONNECT` on `clinic`, `USAGE` on schema `clinic`, and `SELECT` on the four published tables only. The image's `pg_hba.conf` (`host all all all scram-sha-256`) already accepts replication connections. |
| REPLICA IDENTITY | **FULL** on the four tables (decision 4). It was tested first with DEFAULT. Updates were complete, because the flat event uses the after-image. Deletes, however, had placeholders in every non-key column, so the DataStream job could not attribute a cancelled visit to its patient or window (evidence `b2-replica-identity-default-visits.log`). With FULL, the delete event carries the old row, including `patient_id` and `visit_at` (`b2-cdc-events-full.log`). The cost is that updates and deletes write the whole old row to the WAL, which is negligible at the writer's rate. |

**The connector's password** never appears in the connector config. Connect runs with `config.providers=env` (`EnvVarConfigProvider`), with an allow-list of `^CLINIC_CDC_(USER|PASSWORD)$`. The config says `${env:CLINIC_CDC_USER}` and `${env:CLINIC_CDC_PASSWORD}`, and `make cdc-config` shows only these placeholders.

**Decision 8 check.** After the switch to `wal_level=logical`, `make clinic-check` and `make silver` were run once in the `batch` profile. Results: patients 4,986, lesions 7,470, visits 8,128, observations 9,812, with md5 values identical to S2. The reader role is still refused writes. Silver gave image_clinical_rows 10,013, matched 9,810, clinic_flat_rows 9,812, and dropped 2 duplicate sha256 rows, all as before (`b1-wal-batch-recheck.log`).

## 3. Continuous writer (P2-STR-01)

`clinic/writer.py` (psycopg 3) runs as the Compose service `clinic-writer` in the Flink image, whose lock includes psycopg. It connects as `CLINIC_DB_USER`, the schema owner, like the seed. `make writer` starts it in the background, `writer-run` runs it in the foreground for `STEPS`, and `writer-stop` and `writer-logs` stop it and show its output.

| Behaviour | Detail |
|---|---|
| Step | **A new visit** (`INSERT visits`, `visit_type 'follow_up'`) for a random existing patient. Then, for each of that patient's lesions: a **first examination** (`INSERT lesion_observations`) when the lesion has a sample image without an observation (`isic_id` stays real, `NOT NULL` and unique), or else, with probability 0.7, a **re-examination** (`UPDATE` of one of the lesion's observations: the new visit, diameter × U(0.97, 1.06) clipped to 2..40 mm, and new itch/bleeding/changed flags). `observed_at` is the visit time plus 0-15 s. |
| Cancellations | A share of the visits (`--cancel-fraction`, default 0.05) is inserted and then deleted, without examinations. The delete event is a cancelled visit for the DataStream job. |
| Rate | `--rate` visits per second (default 1), using a drift-free clock (`anchor + step / rate`). `--max-steps` stops the writer; by default it runs until stopped. SIGTERM and SIGINT finish the current step first. |
| Transactions | `autocommit=True`, and each step is one transaction: the visit and its examinations. A cancellation is a second transaction. Without autocommit, psycopg's `transaction()` blocks were savepoints inside a single transaction, so every event got the same commit time (found in Part B). |
| Determinism | `random.Random(--seed)` (default 2026) makes every choice. The planner (`plan_step`) is pure: the same seed, anchor and state give the same steps. A sha256 of the plan is printed at the end. State is read in key order at start. |
| Out of order | `--disorder` (default 20 s): each visit time moves back by U(0, disorder), so events arrive out of order but inside the watermark bound. |
| Late events | `--late-fraction` (default 0.02) of the visits are `--late-by` (default 10 min) in the past, behind the watermark. |
| Output | A summary every 100 steps and a final line with steps/s, totals and the plan hash. All rows are synthetic; there is no personal data. |

Measured: at `RATE=2`, the writer committed 2 visits per second (`created_at` per second) and achieved 2.00 steps/s over 76 steps. Since the pool of unobserved images is small (196), most examinations are re-examinations: in one run, 600 steps gave 22 first examinations and 581 re-examinations.

## 4. Event time

Event time is the **source column**: `observed_at` for observations and `visit_at` for visits. Debezium's `source.ts_ms` (the commit time) is kept in each event as `__source_ts_ms`.

Why: the windows describe clinic activity, which happens when the visit happens, not when the row is committed. Only a source column can be out of order or late on purpose, since `ts_ms` always increases. A replay gives the same windows on every run.

Debezium sends `timestamptz` as an ISO-8601 string (`ZonedTimestamp`, e.g. `2026-12-19T10:00:01.234000Z`). The source tables turn it into a `TIMESTAMP_LTZ(3)` computed column, `CAST(CAST(REPLACE(REPLACE(col,'T',' '),'Z','') AS TIMESTAMP(3)) AS TIMESTAMP_LTZ(3))`, with the session time zone set to UTC. A PyFlink unit test checks the parsing.

## 5. Kafka (P2-STR-02, P2-STR-04)

**Broker**: one KRaft node (`broker,controller`, node 1). It has a fixed `CLUSTER_ID` in Compose, which is not a secret, and `auto.create.topics.enable=false`. Heap `-Xms384m -Xmx384m`, named volume `kafka-data`.

| Listener | Bound | Advertised | Used by |
|---|---|---|---|
| `INTERNAL` | `:19092` | `kafka:19092` | Connect, registry, Flink, the tools, the init jobs |
| `EXTERNAL` | `:9092`, published on `127.0.0.1:18310` | `localhost:18310` | host clients |
| `CONTROLLER` | `:9093` | not published | KRaft quorum |

**Topics.** `kafka-init`, a one-shot container, creates the output topics with `--if-not-exists`. Connect creates each CDC topic, from `topic.creation.default.*`, on the first change of its table. `make kafka-topics` lists them with their configuration. Replication factor 1 everywhere (single broker).

| Topic | Partitions | Key | Retention | Written by |
|---|---|---|---|---|
| `cdc.clinic.visits`, `cdc.clinic.lesion_observations` (and `.patients`, `.lesions` once those tables change; the writer does not change them) | 3 | table primary key (Avro record) | 7 days, 512 MB per partition, `delete` | Debezium (`topic.prefix=cdc`) |
| `__debezium-heartbeat.cdc` | 3 | | 7 days | Debezium every 10 s, so the slot advances even when the tables are quiet |
| `stream.lesion-activity` | 3 | `lesion_id` (raw string) | 7 days, 512 MB | Table API job |
| `stream.patient-visits` | 3 | `patient_id` (raw string) | 7 days, 512 MB | DataStream job |
| `stream.late-events` | 1 | none | 7 days, 512 MB | DataStream job (late side output) |
| `_connect-configs` / `-offsets` / `-status` | 1 / 25 / 5 | | compacted | Connect |
| `kafkasql-journal`, `kafkasql-snapshots`, `registry-events` | 1 | | **unlimited** (`retention.ms=-1`) | registry storage (§6) |
| `test.*` (5 topics) | 1 | | default | replay test only; deleted and recreated on each run |

Keying by entity id keeps every change of one entity in one partition, so the order per entity holds. Three partitions leave room for parallelism 2-3 later. At parallelism 1 now, one source subtask reads all three partitions, and idle partitions stop holding the watermark back after 30 s (`scan.watermark.idle-timeout`).

**Consumer groups and lag.** `make kafka-lag` lists the groups matching `GROUPS` (a regex, default `^flink-`) with their committed offset, log-end offset and lag per partition.

| Group | Reads | Commits |
|---|---|---|
| `flink-lesion-activity` | `cdc.clinic.lesion_observations` | at each checkpoint (10 s). Flink restores from its own state; the committed offsets are for monitoring, and for a fresh start without a savepoint (`group-offsets`, else `earliest`). |
| `flink-patient-visits` | `cdc.clinic.visits` | same |
| `test-lesion-activity`, `test-patient-visits` | `test.cdc.*` | replay test (bounded runs) |
| `apicurio-<uuid>` | `kafkasql-journal`, `-snapshots` | Each registry start creates one: KafkaSQL replays the journal from the beginning, so their lag means nothing. `kafka-lag` hides them by default. |

Connect's source connector has no consumer group: its offsets are in `_connect-offsets`.

Measured, with the writer at 1 visit/s: the lag stays at 0-5 records per partition with both jobs running. With the Table API job stopped (savepoint) for 60 s, it grew to 26 / 20 / 17. It drained to 0 / 1 / 0 within 30 s of resuming from the savepoint (`b4-lag.log`).

## 6. Schema Registry + Avro (P2-STR-03)

| Item | As built |
|---|---|
| Service | `schema-registry` (Apicurio 3.4.1). API on container port **8080**, published on `127.0.0.1:18312`. Health is on the management port 9000 (`/health/ready`), not on 8080. Heap `-Xms64m -Xmx256m`, `mem_limit 512m`. |
| Storage | `APICURIO_STORAGE_KIND=kafkasql`, `APICURIO_KAFKASQL_BOOTSTRAP_SERVERS=kafka:19092`. Topics `kafkasql-journal`, `kafkasql-snapshots` and `registry-events`, all with unlimited retention. |
| Why KafkaSQL, not SQL storage on PostgreSQL | It is the lighter option. It reuses the Kafka the stage already runs, with no extra container, database or credentials. The schemas live next to the topics that reference their ids, so a restore of `kafka-data` brings back both. SQL storage would need either a second PostgreSQL (≈ 50-100 MB more and a new secret) or a registry database inside clinic-db, which mixes a platform component into the clinic source system (and its CDC publication and backups). The trade-off: KafkaSQL replays the journal at start (a few seconds for a few dozen schemas), and the journal must never be deleted. |
| Compatibility | Apicurio's global default is NONE. `registry-init`, a one-shot container in the profile, sets `PUT /apis/ccompat/v7/config {"compatibility":"BACKWARD"}` on every `make up`. Subjects have no own rule (`defaultToGlobal=true`), so the global BACKWARD applies. |
| Subjects | `TopicNameStrategy`: `cdc.clinic.visits-key/-value`, `cdc.clinic.lesion_observations-key/-value`, `__debezium-heartbeat.cdc-key/-value` from Debezium (`auto-register`), plus `stream.*-value` and `test.*-value` from the Flink sinks (`avro-confluent.subject`). |
| Wire format | magic byte 0 + 4-byte schema id + Avro body. Debezium writes it with the Apicurio converter; Flink's `avro-confluent` reads and writes it. The tools decode it independently: `flink/tools/avro_wire.py` with fastavro, fetching the schema by id from the registry. |

**Rejection demo** (`make registry-reject-demo`, `flink/tools/reject_demo.py`; exit 0 only if the register attempt is refused with HTTP 409 and the versions are unchanged). It adds a required field without a default (`"referral_code": "string"`) to the latest `cdc.clinic.lesion_observations-value` schema:

```
rule for the subject: BACKWARD (global; subject defaultToGlobal=true)
POST /compatibility/subjects/<subject>/versions/latest?verbose=true → {"is_compatible": false, "messages": ["referral_code at /fields/16"]}
POST /subjects/<subject>/versions → HTTP 409 "Schema being registered is incompatible with an earlier schema for subject
     "cdc.clinic.lesion_observations-value" ... [referral_code at /fields/16]"
the same field as ["null","string"] with default null → is_compatible true (checked, not registered)
versions before [1], after [1]
```

If an incompatible change came from the database, the Debezium task would fail on the 409 and `make cdc-status` would show `FAILED` until the change is made compatible (the README explains this; it is not demonstrated on the real tables).

**Restart proof** (`make registry-restart-check`, evidence `b3-registry.log`): it restarts the registry and waits for `/health/ready`. The log says "Using Kafka-SQL artifactStore". `registry-subjects` lists the same subjects and versions with the global rule BACKWARD, and `kafka-tail TOPIC=cdc.clinic.visits` decodes the old records (schema id 4) through the restarted registry.

## 7. Flink jobs (P2-STR-05, P2-STR-06)

**Session cluster**: one JobManager (`process.size 768m`) and one TaskManager (`process.size 1536m`, **4 slots**: two jobs plus room for a bounded replay run while they run), image `milk10k-data/flink:2.3.1-py3.12` (`flink/Dockerfile`: Flink digest, the Kafka connector and `avro-confluent` jars pinned by sha256, CPython 3.12.14 in `/opt/venv` from the hashed `flink/requirements.txt`, `USER flink`). The `jobs/` and `tests/` folders are mounted read-only. Jobs are submitted with `flink run -d -pyfs jobs -py jobs/<job>.py` from make targets (`flink-submit-table`, `flink-submit-datastream`, `SAVEPOINT=` to resume). The tools (`kafka-tail`, the replay producer and checker, `flink-metrics`) run in a separate `stream-tools` container, in PyFlink local mode, so they never take a session slot.

| | Table API job `flink/jobs/lesion_activity.py` | DataStream API job `flink/jobs/patient_visits.py` |
|---|---|---|
| Input | `cdc.clinic.lesion_observations` | `cdc.clinic.visits` |
| Source | Kafka table, `avro-confluent`, `event_ts` from `observed_at` (§4), `WATERMARK FOR event_ts AS event_ts - <delay>`, `on-event` watermarks, idle timeout 30 s, group `flink-lesion-activity` | the same kind of table on `visit_at`, turned into a DataStream with `to_data_stream` (rowtime and watermarks carry over), group `flink-patient-visits` |
| Key | `lesion_id` (Feast entity `lesion`) | `patient_id` (Feast entity `patient`) |
| Window | `TUMBLE(TABLE observations, DESCRIPTOR(event_ts), <size>)` window TVF | `key_by(patient_id)` → `TumblingEventTimeWindows.of(Time.milliseconds(size))` → Python `ProcessWindowFunction` |
| Computes | `n_examinations` (c, u), `n_first_examinations` (c), `n_reexaminations` (u), `max_diameter_mm`, `any_bleeding`; deletes are skipped | `n_visits` (c), `n_cancelled` (d), `minutes_first_to_last` (first to last kept visit) |
| Late events | Dropped by the window operator and counted in its `numLateRecordsDropped` metric (`make flink-metrics`, Flink UI). | `side_output_late_data` → `stream.late-events`, with source topic, record key, entity, op, event time, `__source_ts_ms`, job, and detection time. |
| Output | `stream.lesion-activity` | `stream.patient-visits`, plus the side output. Both go back to Table sinks with `from_data_stream`, so the registry-aware Avro format works from Python. |

Window sizes and the watermark delay are job arguments (`--window 5m --watermark 1m`, from `WINDOW`/`WATERMARK`). SQL intervals are written as `INTERVAL 'd hh:mm:ss.fff' DAY TO SECOND(3)`, because Flink 2.3 rejects `INTERVAL '300' SECOND`: the default leading precision is 2 digits, and a larger one is "not supported".

**Output schema** (both outputs; lake convention, so the S6 freshen job and the lake readers see the same columns): entity key, `window_start` and `window_end` (`TIMESTAMP(3)`, UTC), the features, `event_timestamp = window_end` (the features hold as of the window end), `ingested_at` (sink processing time), `ingest_run_id` (`stream-<job>-<UTC start>`, or `--run-id`), and `record_hash`. The hash is the sha256 of the '|'-joined feature values, built the same way in SQL (`CONCAT_WS`) and in Python (`window_model.record_hash`), and a unit test checks that both give the same hash.

**Shared code** (`flink/jobs/common.py`, `window_model.py`) is shipped to the cluster with `-pyfs jobs`. `window_model.py` is pure Python: the window and lateness rules, and the feature functions. The DataStream job's window function and the replay checker both use it, and the host tests cover it.

**Bounded mode** (`--bounded`, used by the replay test): it reads from the earliest offset to the latest, sets parallelism 1 and no restarts, and waits for the job to finish. The DataStream job then also sets `python.fn-execution.bundle.size=1`.

**Lateness, live versus replay.** Both use the rule of §4: an event is late when `window_end - 1 ms <= watermark`. In the replay this is exact: one partition, parallelism 1, bundle size 1, and a watermark after every record, so the late set matches `window_model.assign` one to one. Live runs flag fewer events as late, for two reasons. The Kafka source keeps one watermark per partition and emits the minimum over the 3 partitions (an idle partition drops out after 30 s). The DataStream job's Python window operator also sees a new watermark only when its bundle is flushed, so a record late within the same bundle still counts as on time. Live, therefore, an event that is clearly late (the writer's 10-minute-late visits) always reaches `stream.late-events` (DataStream) or `numLateRecordsDropped` (Table API). An event only seconds behind the watermark may still be counted in its window. Late counts from a live run are a lower bound; correctness is proven by the replay.

**Running together** (B6, evidence `b6-jobs.log`): both jobs RUNNING on the session cluster with the writer at 1 visit/s and `WINDOW=1m`. `stream.lesion-activity` and `stream.patient-visits` received windows keyed by entity, and `stream.late-events` received the writer's 10-min-late visits (15 after ≈ 10 min). `flink-metrics` showed `numLateRecordsDropped` 3 on the Table API job's `GlobalWindowAggregate`.

**Downstream.** `stream.lesion-activity` feeds the Feast freshen job (P2-FS-03, S6): an online push per `lesion_id` and an offline append with `event_timestamp`. A CDC event therefore changes the online features after at most window + watermark delay + checkpoint interval (≈ 6 min with the defaults, ≈ 2 min with `WINDOW=1m`).

**Settings found in the spike and kept** (each has a comment in the code):

| Setting | Why |
|---|---|
| `'scan.watermark.emit.strategy' = 'on-event'` | A watermark after every record makes a replay deterministic. `pipeline.auto-watermark-interval=0` instead emits only the final watermark, and no event is ever late. |
| `python.fn-execution.bundle.size = 1` (DataStream job, bounded runs) | The Python window operator only sees a watermark after its bundle is flushed. With the default bundle, a late record in the same bundle was counted as on time. Live runs keep the default bundle size (throughput), so their lateness is decided per bundle. |
| rowtime as `TIMESTAMP_LTZ(3)` | PyFlink's coders do not support `TIMESTAMP(3)` (`LocalDateTime`). The window function reads the `Instant` as seconds/nanos. |
| `Time.milliseconds(...)` for window sizes | PyFlink 2.3.1's window assigners call `size.to_milliseconds()`; `Duration` fails. |
| `OutputTag("late-visits", stream.get_type())` | The late side output carries the input row type; a `STRING` tag fails in the coder. |
| Debezium's `__op` and `__source_ts_ms` renamed to `op` and `source_ts_ms` before `to_data_stream` | PyFlink's `Row.__getattr__` raises `AttributeError` for any name that starts with `_`, so the window function could not read `__op` (found in Part B; inside a class body Python would also mangle `e.__op`) |

## 8. Out-of-order replay test

`make stream-replay-test` (`flink/tests/replay.sh`; the stack must be up; about 50 s). It takes a fixed event list, `flink/tests/replay_events.json`: 12 observations and 9 visits, with a 10 min window and a 5 min watermark. The list has:

- in-order events;
- out-of-order events inside the bound;
- a re-examination, a delete of an observation (not an examination), and a cancelled visit (delete);
- an event exactly on a window bound;
- an event whose watermark lands on the last millisecond of a window;
- late events (two observations, one visit);
- a far event at the end.

Steps:

1. Delete and recreate the five 1-partition `test.*` topics.
2. Write the list in arrival order as Avro through the registry (`replay_produce.py`, local mode, parallelism 1).
3. Run both jobs **bounded** on the session cluster against the test topics.
4. `replay_check.py` reads the outputs as raw bytes and decodes them with `avro_wire` (independent of Flink's format). It compares them field by field with the reference model, `window_model.assign` plus the feature functions, excluding `ingested_at` and `ingest_run_id`. It also checks `event_timestamp = window_end`, and that `stream.late-events` holds exactly the model's late set. Exit 0 only if everything matches.

The rules, the same in the model and in Flink: watermark = largest event time so far − delay, emitted after each event. Windows are `[start, start + size)`, aligned to the epoch. An event is late when `window_end - 1 <= watermark` before it, because Flink fires a window when the watermark reaches its last millisecond.

**Result** (2026-12-19, `b5-replay-test.log`): Table API 6 of 6 windows MATCH (the two late observations dropped); DataStream 5 of 5 windows MATCH, with the cancelled visit counted (`PT_000002 [10:00) n_visits 2, n_cancelled 1`); late side output `['7']` MATCH. **REPLAY TEST PASSED.**

Unit tests: `tests/test_window_model.py` (host, 18 tests) covers the model's edge cases: the bound, the last millisecond, a watermark that never goes back, deletes, the hash text, and the fixture's late set. `flink/tests/test_jobs.py` (Flink test image, `make test-flink`, 7 tests) covers the event-time parsing, the interval literals, the Table API job's query against the model on a file source (including the SQL hash), and the DataStream window function.

## 9. Profile `stream`: services, ports, memory

Trino, Spark and MinIO are off (spec Q11). The profile `stream-jobs` holds `clinic-writer` and `stream-tools`, which are started only by make targets.

| Service | Host port | Heap / Flink memory | `mem_limit` | Peak measured (Part B) |
|---|---|---|---|---|
| `kafka` | 18310 | `-Xms384m -Xmx384m` | 768m | 558 MiB |
| `schema-registry` | 18312 (API 8080) | `-Xms64m -Xmx256m` | 512m | 323 MiB |
| `connect` | 18313 | `-Xms256m -Xmx512m` | **1280m** (was 1g) | 938 MiB at 1g (92 %), 932 MiB at 1280m (73 %) |
| `flink-jobmanager` | 18314 (UI) | `process.size 768m` | 1g | 417 MiB |
| `flink-taskmanager` | none | `process.size 1536m`, 4 slots; Python workers in managed memory | 2g | 1,246 MiB (two jobs) |
| `clinic-db` | 18010 | `shared_buffers=64MB` | 256m | 36 MiB |
| `clinic-writer` | none | Python | 256m | 38 MiB |
| `kafka-init`, `registry-init` | none | one-shot | | |
| `stream-tools` | none | PyFlink local mode, on demand | 1g | not running during the sample |

Memory was sampled with `make stream-stats` (`tools/sample_stats.py`, `docker stats` every 5 s, evidence `b7-memory.log`), with the writer at 1 visit/s and both jobs running. The total peak was **3,471 MiB** (180 s at the old Connect limit) and **3,426 MiB** (120 s after the change), inside the 6 GB budget. Connect ran at 92 % of 1 GiB: 646 MiB anonymous memory with the heap only half grown, plus 261 MiB of page cache. Its limit was raised to 1280m so that a full heap cannot trigger the OOM killer; the sum of the limits of the long-running services is now 6.0 GB.

**Checkpoints and state** (decision 5): `state.backend.type: hashmap`, `execution.checkpointing.interval: 10s`, `execution.checkpointing.dir: file:///flink-data/checkpoints`, savepoints in `file:///flink-data/savepoints`, on the `flink-data` named volume shared by both Flink containers. The state is tiny (open windows per key). On GKE (S5) the same keys point to object storage. Sinks are at-least-once (`sink.delivery-guarantee`), since exactly-once would need Kafka transactions and `read_committed` readers. Outputs are keyed by entity and window, so a replayed window overwrites the same Feast row.

## 10. Make targets, tests, evidence

| Target | Does |
|---|---|
| `up PROFILE=stream` / `down PROFILE=stream` | start (waits for health; the init containers must exit 0) / stop |
| `flink-image`, `flink-test-image` | build the runtime image, and the test image (`--target test`: pytest from the hashed `requirements-test.txt`) |
| `cdc-setup`, `wal-check` | publication, role, grants and replica identity (idempotent) / show them with the server settings and slots |
| `cdc-register`, `cdc-status`, `cdc-config`, `cdc-reset` | create or update the connector (`PUT /connectors/clinic-cdc/config`) / state / config (placeholders only) / stop, delete offsets and connector, drop the slot |
| `writer`, `writer-run`, `writer-stop`, `writer-logs` | the continuous writer (`RATE`, `SEED`, `STEPS`, `WRITER_EXTRA`) |
| `kafka-topics`, `kafka-tail TOPIC= N=`, `kafka-lag GROUPS=` | topics with configs / decode the last records with the registry / lag per group |
| `registry-subjects`, `registry-reject-demo`, `registry-restart-check` | §6 |
| `flink-submit-table`, `flink-submit-datastream`, `flink-jobs`, `flink-metrics`, `flink-stop JOB=` | submit (`WINDOW`, `WATERMARK`, `SAVEPOINT`), list, records and late drops per vertex, stop with a savepoint |
| `stream-replay-test`, `test-flink`, `stream-stats DURATION=` | §8, PyFlink unit tests, memory sample |

Evidence logs (outside the repo, under `DP_REPORTS_DIR/stream/`):

- `b1-wal-batch-recheck.log`
- `b2-replica-identity-default-visits.log` and `b2-cdc-events-full.log`
- `b3-registry.log`
- `b4-lag.log`
- `b5-replay-test.log`
- `b6-jobs.log`
- `b7-memory.log`

Screenshots (decoded CDC events, registry 409, consumer lag, Flink UI with both jobs and the window operator's watermarks, window output): `docs/images/stream-*.png`, listed in the README "Evidence (stage S3)".

## 11. Spike (2026-12-17, throw-away, not committed)

Stack: Kafka 4.4.0 (KRaft), Apicurio 3.4.1 (in-memory), PostgreSQL 18.7 (`wal_level=logical`), Debezium Connect 3.7.1, and a Flink 2.3.1 session cluster from an image built like §7.

| Step | Result |
|---|---|
| PyFlink Table API writes Avro with `avro-confluent` to Apicurio's ccompat URL | worked |
| Table API job: Avro in → tumbling windows → Avro out | worked after switching to `on-event` watermarks |
| DataStream API job: same windows with a late side output | worked after the PyFlink fixes in §7 |
| Debezium pgoutput, least-privilege role, pre-created publication, config provider | connector and task `RUNNING` |
| Flink `debezium-avro-confluent` on Debezium's topic | UPDATE failed with `REPLICA IDENTITY DEFAULT` (no before-image); not used now (flat events) |
| Registry compatibility | global default NONE; with BACKWARD an incompatible schema got HTTP 409 |

Part B confirmed the open points: the flat envelope read by `avro-confluent` works, `EnvVarConfigProvider` works, the KafkaSQL env names are right, and both jobs run at once within the memory budget.

## 12. Risks and open items

| Item | Status / next step |
|---|---|
| Flink image size | 3.14 GB (Flink 1.64 GB + CPython, PyFlink, Beam). **Slim it before the GKE stage**: a multi-stage build that copies only `/opt/venv` and drops build tools; check which Beam extras PyFlink needs. Done: 1.88 GB (multi-stage build; PyFlink's second copy of the Flink jars replaced by links to `/opt/flink`, the unused optional jars removed, one runtime layer; `make test-flink` 7 passed, the replay test passed, both jobs ran on the session cluster). Beam stays: PyFlink 2.3.1 requires it. |
| Spark job image | split into a runtime image and a test image before the GKE stage (pytest must not ship in the runtime image); carried over from the batch stage. Done: `spark/Dockerfile` targets `runtime` and `test` (see the GKE design). |
| clinic-db after a stream run | it now holds writer rows, so batch counts differ from the batch-stage evidence. **For the orchestration stage:** GX row counts are not fixed (`expected_images` is computed from bronze at run time, and no clinic count is checked), and silver's reconciliation (exit 1 on a mismatch) checks identities between counts of the same run, never fixed numbers. But `silver_clinic_observations` expects `observed_at` ≤ the sample release instant (2018-08-14), and the writer's re-examinations and first examinations set `observed_at` to the visit time, so a silver re-run on live clinic-db is expected to fail that expectation (from the code, not run). The DAG must decide: reseed before batch (`clinic-reseed`, reproducible counts), or read live data and change that expectation (for example, bound `observed_at` by the run time). Open; proposal in [orchestration-design.md](orchestration-design.md) §5. |
| Lateness in live windows | per-partition minimum watermark, and decided per bundle in the Python window; exact only in bounded runs (§7 "Lateness, live versus replay"). Documented. |
| Registry journal | KafkaSQL needs `kafkasql-journal` forever (`retention.ms=-1`); deleting `kafka-data` loses the schemas together with the topics that use them. |
| Replication slot while the connector is down | `max_slot_wal_keep_size=1GB`; `make cdc-reset`. |
| At-least-once sinks | a restart can repeat a window; consumers upsert by entity and window. |
| Debezium 3.7.1 on Fedora 41 (end of life) | watch for 3.8 final; the image is reachable only from the host. |
| Flink Kubernetes operator (application mode) | unverified until S5. |

## 13. Time

Part A (spike and design): about 1 h active. Part B: see the stage report and the checklist (active and waiting time are listed separately there).
