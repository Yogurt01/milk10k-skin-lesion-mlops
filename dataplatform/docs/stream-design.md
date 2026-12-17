# Stream stage design: CDC + Kafka + Flink

Status: **design for review (Part A, 2026-12-17)**; nothing in this note is built yet except what the spike (§11) ran in a throw-away stack. Versions and sources: [versions.md](versions.md) "Stream stage". Ports: [ports.md](ports.md). Earlier designs this builds on: [lake-design.md](lake-design.md) (convention columns, entity keys), [batch-design.md](batch-design.md) §2 (clinic-db, the CDC plan).

```
clinic-db (PostgreSQL 18.7, wal_level=logical)          clinic-writer (seeded inserts/updates, late events)
   │ publication clinic_cdc, slot clinic_cdc_slot  ◄──────────┘
   ▼
Debezium Connect 3.7.1 ──Avro (Apicurio converter, Confluent wire format)──► Kafka 4.4.0 (KRaft)
   │                                     │ subjects <topic>-value / -key       cdc.clinic.<table>
   ▼                                     ▼                                       │
Apicurio Registry 3.4.1 (BACKWARD) ◄────── Flink 2.3.1 session cluster (PyFlink, Python 3.12)
                                          ├─ Table API job   → stream.lesion-activity   (→ Feast freshen, S6)
                                          └─ DataStream job  → stream.patient-visits, stream.late-events
```

## 1. Decisions in one table

| Topic | Proposal | Why |
|---|---|---|
| Registry | **Apicurio Registry 3.4.1**, Confluent-compatible API `/apis/ccompat/v7`, storage `kafkasql` | Apache-2.0; its converter is already in the Debezium image; Flink's `avro-confluent` format works against it (spike); 261-264 MiB measured |
| CDC envelope | Debezium `ExtractNewRecordState` (flat rows + `__op`, `__source_ts_ms`, `__deleted`) | the window jobs need an append-only event stream; `REPLICA IDENTITY DEFAULT` is then enough |
| Event time | the source column (`observed_at`, `visit_at`), not Debezium `ts_ms` | §4 |
| Windows | event-time tumbling windows with bounded-out-of-orderness watermarks; Table API drops late events, DataStream routes them to a side output | spec D5; both APIs (P2-STR-06) |
| State | hashmap state backend, checkpoints every 10 s to a local named volume; MinIO/GCS through the S3 plugin in S5 | §9 |
| Kafka UI | none; Kafka CLI + Flink UI + registry API | memory (§9); port 18311 stays reserved |
| Snapshot | `snapshot.mode=no_data`: CDC starts at the current WAL position | the 9,812 seeded rows are already in the lake (batch); replaying them would only create historic windows |

## 2. clinic-db CDC setup (P2-STR-01)

**Server settings** (one service for the `batch` and `stream` profiles; a `wal_level` change needs one restart, harmless for batch): `wal_level=logical`, `max_replication_slots=4`, `max_wal_senders=4`, `max_slot_wal_keep_size=1GB` (a stopped connector cannot fill the disk: PostgreSQL invalidates the slot instead, and `make cdc-reset` recreates it).

**Objects**, created by an idempotent script `clinic-db/cdc-setup.sh` that runs both as an init script (new volume) and through `make -C dataplatform cdc-setup` (the existing volume: init scripts only run on an empty one). It reads the names and the password from the container environment, as the reader-role script does (no secret on a command line or in a committed file):

| Object | Definition |
|---|---|
| Publication | `CREATE PUBLICATION clinic_cdc FOR TABLE clinic.patients, clinic.lesions, clinic.visits, clinic.lesion_observations` (not `seed_info`), created by the schema owner `CLINIC_DB_USER`; the connector runs with `publication.autocreate.mode=disabled`, so it needs no `CREATE` on the database and no table ownership |
| Replication slot | `clinic_cdc_slot` (pgoutput), created by the connector at first start (needs only `REPLICATION`) |
| CDC role | `CLINIC_CDC_USER` / `CLINIC_CDC_PASSWORD` (new names in `.env.example`, empty values): `LOGIN REPLICATION`, no superuser, no `CREATE`; `GRANT CONNECT ON DATABASE clinic`, `GRANT USAGE ON SCHEMA clinic`, `GRANT SELECT` on the four published tables only (Debezium reads table metadata). The official image's `pg_hba.conf` already accepts it (`host all all all scram-sha-256` covers logical replication connections; spike) |
| REPLICA IDENTITY | `DEFAULT` (primary key) on all four tables: with the flat envelope only the after-image is used; deletes carry the key. `FULL` is needed only if a consumer uses Flink's `debezium-*` formats, which reject an UPDATE without a before-image (spike: "The "before" field of UPDATE message is null ... set REPLICA IDENTITY to FULL") |

The connector password never reaches the connector config: Connect runs with `config.providers=env` (`EnvVarConfigProvider`, Kafka 3.5+) and the config says `"database.password": "${env:CLINIC_CDC_PASSWORD}"`; `GET /connectors/clinic-cdc/config` shows only the placeholder (spike checked the same with `FileConfigProvider`; the env provider is [verify] in Part B, file provider is the fallback).

**Schema change needed for the writer (owner question 3).** `lesion_observations.isic_id` is `NOT NULL UNIQUE` and holds real ISIC ids. New observations written by the stream writer have no image, and inventing ISIC-looking ids would be misleading. Proposal: `ALTER COLUMN isic_id DROP NOT NULL` (UNIQUE allows many NULLs), a CHECK that only `data_origin='synthetic'` rows created after the seed may have NULL, and a re-run of the batch join and GX checks to show silver is unchanged (the join is from images to observations on `isic_id`, so NULL rows never match [verify the reconciliation counts in Part B]).

## 3. Continuous writer (P2-STR-01)

`dataplatform/clinic/writer.py` (psycopg 3.3.10), run as Compose service `clinic-writer` in the Flink image (which has psycopg in its lock), started and stopped by make targets. It connects as `CLINIC_DB_USER` (the schema owner, like the seed).

| Behaviour | Detail |
|---|---|
| Events | per step, with fixed probabilities: a **follow-up visit** for an existing patient (`INSERT visits`), then 1-3 **observations** of that patient's lesions (`INSERT lesion_observations`, `isic_id NULL`, values drawn like the seed); or an **update** of a recent observation (`diameter_mm` correction or `bleeding` flag; the trigger sets `updated_at`) |
| Rate | `--rate` steps per second (default 1); `--max-steps` to stop (default: run until stopped) |
| Determinism | `random.Random(--seed)` (default 2026) decides every choice and value; with `--anchor` (a fixed event-time start) and `--no-sleep` the same seed produces the same rows, byte for byte (used by the tests). Entities are chosen from the seeded keys, read once at start in key order |
| Event-time clock | `observed_at` / `visit_at` = anchor + elapsed time (default anchor: start time, so event time ≈ wall clock) |
| Out-of-order | `--disorder` (default 20 s): each event time is moved back by a uniform 0..disorder, so events arrive out of order but inside the watermark bound |
| Late events | `--late-fraction` (default 0.02) of events get an event time `--late-by` (default 10 min) in the past: behind the watermark, so they exercise the late path |
| Output | one transaction per step; a summary line every 100 steps (inserts, updates, late events); no personal data, all rows `data_origin='synthetic'` |

## 4. Event time

Event time is the **source column**: `observed_at` for observations, `visit_at` for visits. Debezium's `source.ts_ms` (commit time) is kept in each event as `__source_ts_ms`.

Why: the windows describe clinic activity, which happens when the visit or observation happens, not when a row is committed. Only a source column can be out of order or late on purpose (the writer controls it; `ts_ms` is always increasing). A replay gives the same windows on every run, while `ts_ms` changes with every run. `__source_ts_ms` is still useful: `now - __source_ts_ms` at the sink is the end-to-end latency shown in the evidence.

An update keeps the observation's `observed_at`, so a correction lands in the observation's window when that window is still open and is late otherwise. Timestamps arrive as ISO-8601 strings (Debezium `ZonedTimestamp` for `timestamptz`, spike: `2026-12-17T10:01:00.000000Z`); the Flink source table turns them into a `TIMESTAMP_LTZ(3)` computed column that carries the watermark.

## 5. Kafka (P2-STR-02, P2-STR-04)

**Broker**: one KRaft node (`process.roles=broker,controller`, node id 1, fixed `CLUSTER_ID` in Compose: not a secret), `auto.create.topics.enable=false`, `KAFKA_HEAP_OPTS=-Xms384m -Xmx384m`, named volume `kafka-data`.

| Listener | Bound | Advertised | Used by |
|---|---|---|---|
| `INTERNAL` | `:19092` | `kafka:19092` | Connect, registry, Flink, init jobs (Compose network) |
| `EXTERNAL` | `:9092`, published `127.0.0.1:18310` | `localhost:18310` | host CLI and tests (ports.md: 18310 → 9092) |
| `CONTROLLER` | `:9093` | not published | KRaft quorum |

**Topics** (created by a one-shot `kafka-init` service with `kafka-topics.sh --create --if-not-exists`, except the CDC topics, which Connect creates from `topic.creation.default.*`; replication factor 1, single broker):

| Topic | Partitions | Key | Retention | Written by |
|---|---|---|---|---|
| `cdc.clinic.patients`, `cdc.clinic.lesions`, `cdc.clinic.visits`, `cdc.clinic.lesion_observations` | 3 | table primary key (Avro) | 7 days, `retention.bytes` 512 MB per partition, `delete` | Debezium (`topic.prefix=cdc`) |
| `stream.lesion-activity` | 3 | `lesion_id` | 7 days | Table API job |
| `stream.patient-visits` | 3 | `patient_id` | 7 days | DataStream job |
| `stream.late-events` | 1 | none | 7 days | DataStream job (side output) |
| `_connect-configs`, `_connect-offsets`, `_connect-status` | 1 / 3 / 1 | | compacted | Connect |
| `kafkasql-journal` | 1 | | compacted (Apicurio storage) | registry |

Keys by entity id keep every change of one entity in one partition, so per-entity order holds (spike: with 3 partitions, events of different keys interleave, per key they stay in order). Three partitions let the jobs run with parallelism 2-3 later; with one Flink slot per job now, idle partitions must not hold the watermark back: `scan.watermark.idle-timeout = 30 s`.

**Consumer groups and lag**: Flink sources use `properties.group.id` `flink-lesion-activity` and `flink-patient-visits` and commit offsets on each checkpoint (Flink reads from its own state; committed offsets exist for monitoring). `make kafka-lag` runs `kafka-consumer-groups.sh --describe` for both groups. The lag demo: stop the Table API job with a savepoint while the writer runs, show lag growing, resume from the savepoint, show it draining. Connect's own group (`connect-cluster`) is shown too.

## 6. Schema Registry + Avro (P2-STR-03)

| Item | Proposal |
|---|---|
| Service | `schema-registry` (Apicurio 3.4.1), container port **8080** published on `127.0.0.1:18312` (ports.md says 8081: Confluent's port; fixed in Part B), heap `-Xmx256m`, `mem_limit 512m` |
| Storage | `APICURIO_STORAGE_KIND=kafkasql` with `APICURIO_KAFKASQL_BOOTSTRAP_SERVERS=kafka:19092` [verify the env names in Part B]. The default in-memory storage loses every schema on restart: ids would then change while the topics still hold messages that point to the old ids |
| Subjects | Confluent `TopicNameStrategy`: `cdc.clinic.<table>-key`, `cdc.clinic.<table>-value`, `stream.lesion-activity-value`, `stream.patient-visits-value`, `stream.late-events-value` (spike: Apicurio shows Debezium's subjects through ccompat exactly like this) |
| Wire format | magic byte 0 + 4-byte id + Avro body: Debezium's Apicurio converter with its 4-byte id handler and `contentId`; Flink's `avro-confluent` and `debezium-avro-confluent` read and write it (spike decoded output with fastavro using the id from the registry) |
| Compatibility | Apicurio's global default is **NONE** (spike: `GET /config` → `{"compatibilityLevel":"NONE"}`). `kafka-init` sets `PUT /apis/ccompat/v7/config {"compatibility":"BACKWARD"}` globally. BACKWARD lets consumers on the new schema read old data: Debezium's optional columns (nullable, default null) pass; a new required field or an incompatible type change fails |
| Producers | Debezium registers automatically (`auto-register=true`); Flink's sinks register their output schema under `avro-confluent.subject` |

**Rejection demo** (`make registry-reject-demo`, run in the spike): register a copy of the current `stream.lesion-activity-value` schema plus a required field without default (`"site": "string"`) through ccompat:

```
POST /apis/ccompat/v7/compatibility/subjects/<subject>/versions/latest → {"is_compatible":false}
POST /apis/ccompat/v7/subjects/<subject>/versions → HTTP 409, "Schema being registered is incompatible with an earlier
     schema for subject ..., list of diff types: [site at /fields/2]"
same field as ["null","string"] with default null → HTTP 200, new version
```

The target prints the subject's versions before and after (unchanged after the rejection). What happens when the incompatible change comes from the database: the Debezium task fails on the 409 and `make cdc-status` shows `FAILED` until the schema change is made compatible; described in the README, not demoed on the real tables.

## 7. Flink jobs (P2-STR-05, P2-STR-06)

Session cluster: one JobManager and one TaskManager (2 slots), image `milk10k-data/flink:2.3.1-py3.12` (`dataplatform/flink/Dockerfile`: Flink digest, the two jars, CPython 3.12.14 + `flink/requirements.txt` with `--require-hashes`, `USER flink`). Jobs are submitted with `flink run -py` from make targets; job arguments carry window size, watermark delay and `ingest_run_id`.

| | Table API job `lesion_activity.py` | DataStream API job `patient_visits.py` |
|---|---|---|
| Input | `cdc.clinic.lesion_observations` | `cdc.clinic.visits` |
| Source | Kafka table, `avro-confluent`, `event_ts AS TO_TIMESTAMP_LTZ(...observed_at...)`, `WATERMARK FOR event_ts AS event_ts - INTERVAL '1' MINUTE` | the same kind of source table, turned into a DataStream with `to_data_stream` (rowtime and watermarks carried over) |
| Key | `lesion_id` (Feast entity `lesion`) | `patient_id` (Feast entity `patient`) |
| Window | `TUMBLE(..., INTERVAL '5' MINUTES)` window TVF | `TumblingEventTimeWindows.of(Time.minutes(5))` + `ProcessWindowFunction` |
| Computes | `n_observations` (`__op='c'`), `n_updates` (`__op='u'`), `max_diameter_mm`, `any_bleeding` | `n_visits`, `n_first_visits`, `n_follow_ups`, `minutes_since_previous_visit` (Python logic over the window's sorted elements) |
| Late events | dropped by the window operator (Flink metric `numLateRecordsDropped`, visible in the UI) | `side_output_late_data` → `stream.late-events` (the event plus `late_by_ms`, `job`) |
| Output | `stream.lesion-activity` | `stream.patient-visits` (written through a Table sink: the stream goes back with `from_data_stream`, so the registry-aware Avro format is used from Python) |

**Output schema** (both outputs; follows the lake convention so the S6 freshen job and the lake readers see the same columns): entity key, `window_start`, `window_end` (`TIMESTAMP(3)`, UTC), the features above, `event_timestamp = window_end` (the features are true as of the window end), `ingested_at` (sink processing time), `ingest_run_id` (job argument: `stream-<job>-<start time>`), `record_hash` (sha256 of the feature values, as in silver/gold).

**Downstream.** `stream.lesion-activity` is the input of the Feast freshen job (P2-FS-03, S6): online push per `lesion_id`, offline append with `event_timestamp`, so a new CDC event changes online features after at most window + watermark delay + checkpoint interval (≈ 6 min with the defaults; `WINDOW=1m` for the video). The [EXT] prediction-event path (S8a) reuses the Table API job as a template: the API publishes to `serving.prediction-events` (Avro, its own subject), and a third job windows predictions per class for the drift view; topic and subject names are reserved now, nothing is built in this stage.

**Settings found in the spike** (each one changes results, so they are in the job code with a comment):

| Setting | Why |
|---|---|
| `'scan.watermark.emit.strategy' = 'on-event'` on the source table | a watermark after every record makes a replay deterministic. Setting `pipeline.auto-watermark-interval=0` instead turns periodic watermarks off for the Kafka source: only the final watermark is emitted and **no** event is ever late (spike: the late record was counted) |
| `python.fn-execution.bundle.size = 1` in the DataStream job's replay test | the Python window operator only sees a watermark after its bundle is flushed; with the default bundle, a late record in the same bundle was counted (spike); production keeps the default bundle size (throughput) and accepts that lateness is decided per bundle |
| event-time column as `TIMESTAMP_LTZ(3)` in the DataStream job | PyFlink's coders do not support `TIMESTAMP(3)` (`LocalDateTime`): "Unsupported type_info LocalTimeTypeInfo<LOCAL_DATE_TIME>" |
| `Time.minutes(...)` (`pyflink.common.time.Time`) for window sizes | PyFlink 2.3.1's window assigners still call `size.to_milliseconds()`; `Duration` fails |
| `OutputTag("late", stream.get_type())` | the late side output carries the input row; a `STRING`-typed tag fails in the coder |

## 8. Out-of-order replay test

A fixed event list (committed JSON, a few dozen events over 3 lesions and 2 patients) with: in-order events, out-of-order events inside the watermark bound, late events behind it, updates of open and of closed windows, and one far event at the end that moves the watermark past every window. Example, window 10 min and watermark 5 min (the spike's data):

| Arrival | Key | Event time | Watermark after | Expected |
|---|---|---|---|---|
| 1 | PT_1 | 10:01 | 09:56 | window [10:00,10:10) |
| 2 | PT_1 | 10:03 | 09:58 | same window |
| 3 | PT_1 | 10:12 | 10:07 | window [10:10,10:20) |
| 4 | PT_2 | 10:07 | 10:07 | out of order, on time: window [10:00,10:10) still open |
| 5 | PT_2 | 10:16 | 10:11 | closes [10:00,10:10): PT_1 n=2, PT_2 n=1 |
| 6 | PT_2 | 10:02 | 10:11 | **late**: dropped (Table API) / `stream.late-events` (DataStream) |
| 7 | PT_9 | 10:40 | 10:35 | closes [10:10,10:20); end of input closes the rest |

Spike result for exactly this list: Table API output `PT_1 [10:00,10:10) n=2`, `PT_2 [10:00,10:10) n=1`, `PT_2 [10:10,10:20) n=1`, `PT_1 [10:10,10:20) n=1`, `PT_9 [10:40,10:50) n=1`; DataStream the same windows plus `LATE (IL_3, PT_2, 10:02)`.

**How the test asserts it.** A pure-Python reference model (`stream_reference.py`, no Flink) computes the expected windows and the late set from the event list, window size and watermark delay, with the same rules (watermark = max event time − delay, emitted after each event; an event is late when its window end ≤ the watermark). Then:

1. Unit tests check the reference model against the hand-written table above and edge cases (an event exactly on a window bound, an event equal to the watermark).
2. The integration test `make stream-replay-test` (stack up) writes the list in arrival order as Avro to 1-partition test topics (`test.*`, deleted and recreated each run), runs both jobs **bounded** (`scan.bounded.mode=latest-offset`, `on-event` watermarks, parallelism 1, bundle size 1), reads the outputs back (raw bytes, schema id → registry → fastavro, independent of Flink's format) and compares them with the reference model, field by field, `ingested_at` and `ingest_run_id` excluded. It also checks that `stream.late-events` holds exactly the late set.

## 9. Profile `stream`: services, ports, memory

Trino, Spark and MinIO are off (spec Q11). Measured values are from the spike (`docker stats`, two samples; the first with all jobs just finished, the second after a CDC read).

| Service | Host port | Heap / Flink memory | `mem_limit` | Spike measured |
|---|---|---|---|---|
| `kafka` | 18310 | `-Xms384m -Xmx384m` | 768m | 383-402 MiB |
| `schema-registry` | 18312 | `-Xms64m -Xmx256m` | 512m | 261-264 MiB |
| `connect` | 18313 | `-Xms256m -Xmx512m` | 1g | 652-700 MiB |
| `flink-jobmanager` | 18314 (UI) | `jobmanager.memory.process.size: 768m` | 1g | 300-352 MiB |
| `flink-taskmanager` | none | `taskmanager.memory.process.size: 1536m` (spike 1280m), 2 slots; Python workers use managed memory | 2g | 388-863 MiB (one job at a time in the spike) |
| `clinic-db` | 18010 | `shared_buffers=64MB` | 256m | 34-48 MiB |
| `clinic-writer` | none | Python | 128m | not measured |
| `kafka-init` | none | one-shot | | |

Sum of limits 5.6 GB, inside the 6 GB budget; expected peak with both jobs and the writer running **about 3.5 GB** (spike sum 2.9 GB with one job; [verify] with two jobs in Part B). Images: Flink image 3.14 GB on disk (Flink 1.64 GB + Python, PyFlink, Beam), Debezium 2.28 GB, Apicurio 1.16 GB, Kafka 0.70 GB.

**Checkpoints and state.** Recommendation: **local now** (`state.backend.type: hashmap`, `execution.checkpointing.interval: 10s`, `execution.checkpointing.dir: file:///flink-data/checkpoints`, `execution.checkpointing.savepoint-dir: file:///flink-data/savepoints` on a named volume shared by both Flink containers). MinIO is in the `lake` profile, which is off during this stage (one stack at a time, Q11), and the state is tiny (a few windows per key). On GKE (S5) the same keys point to object storage through the `flink-s3-fs-presto` plugin (`/opt/flink/plugins/s3-fs-presto/`, 2.3.1 jar pinned by checksum then) or GCS; that is an S5 task, not built now. Sinks are at-least-once (exactly-once needs Kafka transactions and `read_committed` readers); outputs are keyed by entity and window, so a replayed window overwrites the same Feast row.

## 10. Make targets, tests, evidence

| Target | Does |
|---|---|
| `up PROFILE=stream` / `down` | existing targets |
| `flink-image`, `flink-test-image` | build the runtime image, and a test image (`--target test`: the runtime image plus pytest from the hashed `test` group export) so pytest never ships in the runtime image |
| `cdc-setup` | publication, role and grants on the running clinic-db (idempotent) |
| `cdc-register`, `cdc-status`, `cdc-reset` | create or update the connector from `connect/clinic-cdc.json` (`PUT /connectors/clinic-cdc/config`), show connector and task state, drop slot + connector offsets |
| `writer`, `writer-stop` | start or stop the continuous writer (`RATE`, `SEED`) |
| `flink-submit-table`, `flink-submit-datastream`, `flink-jobs`, `flink-stop JOB=` | submit, list, stop with savepoint |
| `kafka-topics`, `kafka-tail TOPIC=`, `kafka-lag` | describe topics, decode the last messages with the registry, show consumer-group lag |
| `registry-subjects`, `registry-reject-demo` | §6 |
| `stream-replay-test` | §8 integration test |
| `test`, `test-flink` | host unit tests (writer, reference model); PyFlink unit tests in the test image |

**Tests.** Host (main uv project): writer determinism (same seed and anchor give identical rows; late and out-of-order fractions within bounds), the reference model, connector JSON (no secret value, `publication.autocreate.mode=disabled`). Flink test image: each job's window logic on a small in-memory input (`from_elements` with rowtime) against the reference model. Integration: `stream-replay-test` (§8) and a CDC check (writer with a fixed seed, `--max-steps 50`: the CDC topics get the expected number of `c` and `u` events; all subjects exist and the global rule is BACKWARD).

**Evidence to collect**: CDC events with `__op`, keys and `__source_ts_ms` (`make kafka-tail TOPIC=cdc.clinic.lesion_observations`); window output with `window_start`/`window_end` (`make kafka-tail TOPIC=stream.lesion-activity`); the replay test passing; lag growing and draining (`make kafka-lag` before and after the savepoint pause); the 409 rejection (`make registry-reject-demo`); `docker stats` peak.

**Screenshots for the owner** (`dataplatform/docs/images/stream-*.png`): Flink UI <http://localhost:18314> (running jobs, the Watermarks tab of a window operator, Checkpoints tab); terminal: `make kafka-lag`, `make kafka-tail TOPIC=stream.lesion-activity`, `make registry-reject-demo`, `make stream-replay-test`, `make cdc-status`. Check each for user or host names, paths and credentials before committing, as in S2.

## 11. Spike (2026-12-17, throw-away, not committed)

Stack: Kafka 4.4.0 (KRaft), Apicurio 3.4.1 (in-memory), PostgreSQL 18.7 (`wal_level=logical`), Debezium Connect 3.7.1, Flink 2.3.1 session cluster from an image built like §7 (Flink digest + the two jars + CPython 3.12.14 + the hashed `flink/requirements.txt`, 54 packages; the four sdists built in the image).

| Step | Result |
|---|---|
| PyFlink Table API writes Avro with `avro-confluent` to Apicurio's ccompat URL | worked; subject `spike.avro.in-value` registered, id 1 |
| Table API job: Avro in → 10-min tumbling windows (5-min watermark) → Avro out | worked; output decoded independently (magic 0, schema id 2); window results as §8 after switching to `on-event` watermarks |
| DataStream API job: same windows with a late side output | worked after the three PyFlink fixes in §7 |
| Debezium pgoutput, least-privilege role, pre-created publication, password through a config provider | connector and task `RUNNING`; config shows `${file:...}` only |
| Flink `debezium-avro-confluent` reads Debezium's Apicurio-encoded topic | decoding worked; UPDATE failed with `REPLICA IDENTITY DEFAULT`; with `FULL`: `+I`, `-U`/`+U`, `-D` as expected |
| Registry compatibility through ccompat | global default NONE; with BACKWARD an incompatible schema got HTTP 409, a compatible one became version 2 |
| Memory | §9 |

Not covered by the spike, first things to check in Part B: the flat envelope (`ExtractNewRecordState`) read by `avro-confluent` (record names differ between Debezium's writer schema and Flink's reader schema; the nested Debezium records already resolved in the spike, so it is expected to work [verify]; fallback: the proven `debezium-avro-confluent` + `REPLICA IDENTITY FULL` with a changelog-to-event step); `EnvVarConfigProvider`; Apicurio `kafkasql` env names; both jobs running at once (memory).

## 12. Risks and fallbacks

| Risk | Spec | Fallback |
|---|---|---|
| PyFlink with Kafka + Avro + registry | Q8 | **verified** in the spike for both APIs; if a later version breaks it: JSON with an embedded schema on the Flink side while Debezium keeps Avro. The Flink Kubernetes operator (application mode) stays unverified until S5 |
| RAM above 6 GB with two jobs | Q11 | TaskManager 1 slot and jobs one at a time; Connect heap 384m; Debezium's image could be swapped for a slimmer Connect build later |
| Ageing versions | Q13 | everything pinned to Dec 2026 releases (versions.md). Debezium 3.7.1 runs on Fedora 41 (end of life): watch for a 3.8 final; the image is not reachable from outside the host |
| PyFlink API behind the Java API (`Time`, `LocalDateTime` coder) | | workarounds in §7, each with a comment and a test |
| Watermarks held by idle partitions | | `scan.watermark.idle-timeout = 30 s`; the replay test uses 1-partition topics |
| Replication slot keeps WAL while the connector is down | | `max_slot_wal_keep_size=1GB`; `make cdc-reset` |
| Registry ids lost on restart | | `kafkasql` storage (in-memory default only in tests) |
| Python sdists in the image build | | built from hash-checked sdists; fallback: a wheel stage that builds them once |
| Deterministic lateness in Python windows | | bundle size 1 in tests; production lateness is decided per bundle (documented) |

## 13. Estimate

Spec: 18 h active. Spike and design took about 1 h of it. Remaining build, by task: STR-01 (CDC setup, writer, schema change) 3 h; STR-02 (Kafka, Connect, connector) 2.5 h; STR-03 (registry, rule, demo) 1.5 h; STR-04 (topics, groups, lag demo) 1.5 h; STR-05/06 (image, two jobs, reference model, replay test) 5 h; docs, screenshots list, checks 2 h. Total about 16.5 h.
