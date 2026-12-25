# Feature store design: Feast

Feast serves the gold feature tables. Point-in-time training sets come from the Iceberg tables of the lake (offline store). The latest values come from the Feast redis online store, served by Valkey (Redis-compatible, BSD-3). A Kafka consumer pushes the stream windows of `stream.lesion-activity` into both stores. Versions and sources: [versions.md](versions.md), section "Feature store stage". Ports: [ports.md](ports.md). Earlier stages: [lake-design.md](lake-design.md) §5 (entity keys, `event_timestamp`), [batch-design.md](batch-design.md) §4 (gold tables), [stream-design.md](stream-design.md) §6-§7 (registry, window outputs), [orchestration-design.md](orchestration-design.md) §3.4 and §4.1 (the task factory).

Memory budget: about 5 GB. The freshen demo runs the stream stage, MinIO, the catalog database and Valkey together; Trino, Spark (outside short jobs) and Airflow stay off then (§7).

This note was written as a design and then built. §9 is the spike, §10 the results of the build, and §11 the decisions. The places where the build changed the design are marked **Built:**.

## 1. Choices at a glance

| Question | Choice | Why (short) |
|---|---|---|
| Feast | **0.69.0** with the `spark` and `redis` extras, in the existing uv project (dependency group `feast`) | the newest stable release; it locks without moving any existing pin (versions.md) |
| Offline store | **Spark offline store**: gold views read the Iceberg tables through the lake's JDBC catalog (`SparkSource(table=...)`); the push target is an **`IcebergSource`** on the same catalog (`catalog_type: sql`) | the only option that does point-in-time joins on the lake tables in place and can also append pushed rows to them (§2) |
| Online store | **Feast redis online store, served by Valkey 9.2.2** (Redis-compatible, BSD-3) | Redis 8 is RSALv2/SSPLv1/AGPLv3 (versions.md) |
| Registry | **SQL registry** in its own database `feast_registry` on the existing `catalog-db`, with its own role | several processes (apply, the Airflow task, the consumer, tests) share one registry; no additional container (§3.4) |
| Where Feast runs | **one Feast image** built FROM the Spark job image, plus the Feast packages (without the PyPI `pyspark`) | the Spark offline store needs the same Spark, Iceberg jars and catalog settings as the jobs; the job image itself is unchanged |
| Materialise | an Airflow task `feast_materialize` between `gold` and `snapshot_report`, built by the same factory with the Feast image | §4 |
| Freshen job | a small **Python consumer** (confluent-kafka + fastavro, schemas by id from Apicurio) that calls `push(to=ONLINE_AND_OFFLINE)`; same Feast image, never starts a JVM | §5 |

## 2. Offline store

### 2.1 Options

The lake keeps every gold table in Iceberg with a JDBC catalog on PostgreSQL (`catalog-db`). The criteria, in order: (1) the store supports `offline_write_batch`, so that a push can reach it; (2) correct point-in-time joins on the gold tables; (3) memory; (4) it works on GKE later; (5) no second copy of the data.

| Option | (1) offline write | (2) point-in-time joins | (3) memory | (4) GKE | (5) one copy |
|---|---|---|---|---|---|
| **Spark offline store + `SparkSource(table=...)`** for gold, **`IcebergSource(catalog_type="sql")`** for the push target | **yes**, for `IcebergSource` (PyIceberg `append`, no JVM). For `SparkSource` only with `path`, not with `table` or `query` (`NotImplementedError` in 0.69.0) | **yes**, Spark SQL over the Iceberg tables (checked in the spike and by the tests of §6) | a local Spark driver for retrievals and materialise: about 1 GiB (§10.7); the push needs no JVM | the same image and catalog; Spark local in a pod, or the Spark Operator | **yes**: reads and writes the lake tables in place |
| Trino offline store (contrib) | **no** `offline_write_batch` in 0.69.0 | yes, through Trino's Iceberg connector | Trino needs about 1-1.5 GB more and is off in this stage | Trino on GKE is not planned | yes |
| `IcebergSource` for all views (Spark store) | yes | yes, but each retrieval scans the **whole** table through PyIceberg into Arrow and then into Spark (`_register_iceberg_temp_view`) | grows with the table size: fine for 11,586 image rows, not for the full data set | yes | yes |
| Iceberg REST catalog + `IcebergSource(catalog_type="rest")` | yes | as above | as above, plus a REST catalog service | a REST catalog would have to be added | yes, but the catalog would change (JDBC → REST, a migration of the lake) |
| Parquet export of gold + file or DuckDB offline store | yes (file and DuckDB stores write Parquet) | yes | small (no JVM) | the export lives in object storage | **no**: a second copy that has to be refreshed after every gold run, and pushed rows land in the copy, not in the lake |

### 2.2 Choice and fallback

**Spark offline store.** Gold feature views read `lake.gold.*` with `SparkSource(table=...)`. The stream feature view has a `PushSource` whose batch source is an `IcebergSource` on the same JDBC catalog, so a push appends rows to an Iceberg table of the lake (`lake.stream.lesion_activity`), which Spark, Trino and Feast's own retrievals read. The Spark session of the store gets the catalog settings from the image's `spark-defaults.conf` and the database account from the environment (`${CATALOG_DB_USER}` in `feature_store.yaml`, which Feast expands with `os.path.expandvars`). PyIceberg takes its catalog URI and S3 keys from `PYICEBERG_CATALOG__LAKE__*` variables, which `feature_repo/lake_env.py` builds from the same environment with URL quoting, so no credential is stored in the registry.

**Fallback:** Parquet export of gold into MinIO with the DuckDB offline store and a Parquet push target. It drops the JVM but makes a second copy (criterion 5).

## 3. Entities, feature views, timestamps, registry

The repository is `feature_repo/`: `feature_store.yaml`, `entities.py`, `gold_views.py`, `stream_views.py` and `lake_env.py`. `.feastignore` keeps `jobs/` (the scripts) and `tests/` out of `feast apply`.

### 3.1 Entities

| Entity | Join key | Source of keys |
|---|---|---|
| `image` | `isic_id` | `gold.image_features`, `gold.image_labels` |
| `lesion` | `lesion_id` | `gold.lesion_features`, `stream.lesion-activity` |
| `patient` | `patient_id` (synthetic clinic data) | `gold.patient_features` |

### 3.2 Feature views

| Feature view | Source | Features | TTL | Online |
|---|---|---|---|---|
| `image_features` | `lake.gold.image_features` (`SparkSource`) | 25: metadata (`age_approx`, `sex`, `anatom_site_general`), size (`pixels_x`, `pixels_y`, `file_bytes`, `aspect_ratio`), the 11 image statistics, the clinic observation (`has_clinic_observation`, `diameter_mm`, `itch`, `bleeding`, `changed_recently`, `fitzpatrick_skin_type`, `days_since_lesion_first_seen`). `lesion_id`, `patient_id`, `dataset_id`, `dhash` and the lake columns are not features | 0 (none: a version holds until the next one) | yes |
| `lesion_features` | `lake.gold.lesion_features` | 20: `site`, `n_images`, `n_observations`, `n_visits`, `max_diameter_mm`, `any_bleeding`, `any_itch`, `days_followed`, the 11 `avg_*` image statistics, `n_metadata_conflicts` | 0 | yes |
| `patient_features` | `lake.gold.patient_features` | 7: `n_lesions`, `n_visits`, `n_observations`, `sex`, `fitzpatrick_skin_type`, `age_at_last_visit`, `days_between_first_and_last_visit` | 0 | yes |
| `lesion_activity` (stream view) | `PushSource` `lesion_activity_push`, batch source `lake.stream.lesion_activity` (`IcebergSource`) | 5: `n_examinations`, `n_first_examinations`, `n_reexaminations`, `max_diameter_mm`, `any_bleeding` of the last closed window | **1 day** (activity older than a day counts as missing) | yes |

`gold.image_labels` is not a feature view. A training set starts from it: its rows (`isic_id`, `event_timestamp`, the labels) are the entity rows of `get_historical_features`, so a label can never come from a feature view (§6, check 4). Retrievals use `full_feature_names=True` when views are combined, because `max_diameter_mm` exists in two views.

**Backlog:** a `patient_activity` view from `stream.patient-visits` (entity `patient`). The freshen job covers lesions only.

### 3.3 Timestamps

The lake convention (lake-design §5) maps directly: `event_timestamp` is the Feast `timestamp_field` (when the fact became true at the source, UTC) and `ingested_at` is the `created_timestamp_column` (tie-break when two rows share an `event_timestamp`). Gold is insert-only and versioned, so every version stays readable, and the point-in-time join picks, per entity row, the latest version with `event_timestamp <=` the row's timestamp (inclusive). For the stream view `event_timestamp = window_end` (stream-design §7): a window's features hold from its end.

`max_diameter_mm` is `decimal(4,1)` in gold and comes back as Python `Decimal` from the offline store; the Feast schema declares `Float64`, and the online store holds a float. Pushed timestamps are nanoseconds in pandas; PyIceberg 0.12.0 refuses them unless `PYICEBERG_DOWNCAST_NS_TIMESTAMP_TO_US_ON_WRITE=true` is set (the Feast image sets it; the lake stores microseconds anyway).

### 3.4 Registry

`registry_type: sql` with `path: postgresql+psycopg://${FEAST_REGISTRY_DB_USER}:${FEAST_REGISTRY_DB_PASSWORD}@catalog-db:5432/feast_registry` and `cache_ttl_seconds: 60`. The database and its role come from `catalog-db/initdb/02-feast-registry.sh`. It runs on a new volume, and through `make feast-registry-setup` on a running database (idempotent). The role has `LOGIN` and no other privilege (no superuser, `CREATEDB` or `CREATEROLE`). It owns `feast_registry` and its `public` schema. `CONNECT` on the Iceberg catalog database is revoked from `PUBLIC`, so the role cannot connect there; `feast-registry-setup` shows the refusal. The two values are in `.env` (`make feast-secrets` fills them with random hex).

## 4. Online store and materialise

**Valkey** (service `valkey`, profiles `features`, `freshen`, `orchestration`). Feast's store type `redis` talks to it with redis-py. It runs without persistence (`--save "" --appendonly no`): the online store is a cache that `materialize` and the consumer rebuild. It has `maxmemory 192mb` with `noeviction` and a 256 MB container limit. The password comes from `VALKEY_PASSWORD`; the server reads it from stdin (`valkey-server -`), so it is not on the server's command line. Feast's `connection_string` is `valkey:6379,password=${VALKEY_PASSWORD}`. Online keys end with the Feast project name, so the test project of §6 never touches the keys of `milk10k`.

**Airflow task.** `feast_materialize = lake_job("feast_materialize", ["python", ".../feature_repo/jobs/materialize.py"], image=feast_image(), secret_env=FEAST_SECRET_ENV, bind_mounts={})`, between `gold` and `snapshot_report`, in the `spark` pool (it starts a local Spark driver). The factory (`dp_common/runner.py`) gained three optional arguments:

- `image`: `DP_FEAST_IMAGE`, the Feast image tagged with the commit of its code;
- `secret_env`: the lake MinIO user, the catalog account, the registry role and the Valkey password, never a clinic account;
- `bind_mounts`: none for this task.

The KubernetesPodOperator branch takes `image` the same way; its Secret for the Feast task is decided in the GKE block. `feast apply` is not a DAG task: it changes definitions, so it runs from a make target.

**Built: the whole time range on each run, not `materialize_incremental`.** Gold's `event_timestamp` is the source time. A new gold version can therefore carry a time before the end of the last materialise, and an incremental window (last end → now) would miss it. With TTL 0 and no earlier run, `materialize_incremental` would also start only one year back (Feast's default), and gold has versions from 2015. `materialize.py` runs `materialize(2000-01-01 → now)` for the three gold views. A re-run is idempotent: the redis store skips a row that is not newer than the stored one. The three tables have about 27,000 rows, and the run takes 9 s (§10.2).

## 5. Freshen job

### 5.1 Options

| Option | How | Against |
|---|---|---|
| **Python consumer** (chosen) | confluent-kafka consumer of `stream.lesion-activity`, Avro decoded with fastavro and the writer schema fetched by id from Apicurio (`/apis/ccompat/v7/schemas/ids/<id>`, cached), then `store.push("lesion_activity_push", df, to=ONLINE_AND_OFFLINE)` | one more small container |
| Feast `KafkaSource` + Spark streaming processor | Feast's stream feature view reads Kafka itself | Spark Structured Streaming in a JVM (about 1-1.5 GB) running all the time; the Confluent wire format (magic byte + schema id) is not Feast's `AvroFormat` |
| Flink sink calling the Feast feature server `/push` | a PyFlink sink with HTTP calls | needs the feature server running (another service) and HTTP calls inside a Flink operator; at-least-once retries are harder to reason about |
| Push to the online store only | the course lab's way | the stage asks for both stores |

### 5.2 Consumer

`feature_repo/jobs/freshen.py` (service `feast-freshen`, profile `freshen-jobs`, 512 MB limit; `make freshen-start` / `freshen-stop`); decoding and the push frame are in `jobs/activity.py`.

- Group `feast-freshen`, `enable.auto.commit=false`, `auto.offset.reset=earliest`. Each poll takes up to 500 records or 1 s; the batch becomes one DataFrame and **one push**; then the offsets are committed synchronously. A crash between push and commit replays the batch (at-least-once). `docker stop` (SIGTERM) finishes the current batch, commits and leaves the group.
- **Replays.** Online, Feast's redis store skips a row whose event time is not newer than the stored one (`redis.py`: "Skip only if older OR exact same instant"), so a replayed window changes nothing. Offline, a replay appends the same rows again: same `lesion_id`, `window_end`, values and `record_hash`, and a later `ingested_at`. The point-in-time join returns the same values, because the duplicates are equal. §10.4 shows both after a forced replay.
- **Columns** of `lake.stream.lesion_activity`: the Flink output (stream-design §7) plus `ingested_at` = the consumer's write time (the lake convention). `jobs/push_table.py create` creates the table (Spark DDL) before the first push; `make feast-apply` runs it.
- **Built:** the table has **no partition transform**: PyIceberg 0.12 needs the optional `pyiceberg-core` package for `days(...)`, and Feast's retrieval of an `IcebergSource` reads the whole table anyway. `lesion_id` is nullable in the table: Feast builds the Arrow table of a push from pandas with every field nullable, and PyIceberg refuses to append an optional field into a required one. Flink never emits a null key.
- **No stale reads.** `feature_store.yaml` sets `spark.sql.catalog.lake.cache-enabled: "false"`, so a Spark session that read a table before a push sees the new snapshot in its next query. The spike had shown the opposite with the default cache. Retrievals of the stream view go through PyIceberg and load the table fresh each time. A test pushes and then retrieves in the same process (§6).
- **Upkeep.** Each push is one Iceberg append: one snapshot and one small file. `make feast-compact` runs `jobs/push_table.py compact`: `rewrite_data_files`, then `expire_snapshots` older than `EXPIRE_MINUTES` (default 60), keeping the last `KEEP_SNAPSHOTS` (default 5). It is a Spark commit while the consumer appends; the run in §10.5 did that without a conflict. Schedule: after each freshen demo here. On GKE it becomes a daily job next to the consumer: at one push per minute that is about 1,440 snapshots a day.
- **Restart:** offsets are in Kafka, so a restarted consumer continues after the last committed batch (§10.4).

### 5.3 "Within a stated time"

The path: the writer commits an observation in clinic-db → Debezium → `cdc.clinic.lesion_observations` → Flink closes the window when the watermark passes its end → `stream.lesion-activity` → consumer → Valkey.

- **Marker test** (`make freshen-latency RUNS=3`, `jobs/latency.py`, service `feast-latency`, the only Feast container with the clinic owner account). It picks a random lesion whose online `max_diameter_mm` is not the marker. It updates one of the lesion's observations (a re-examination: `diameter_mm` 99.9, `observed_at = now()`) and takes `T_commit` when the commit returns. It then polls `get_online_features` every 200 ms until the value is 99.9 (`T_online`). The writer runs at 1 event/s meanwhile, because later events move the watermark. Measured: `T_online − T_commit`. The test then reads the window's row in the push table and runs `get_historical_features` at `window_end` (expects 99.9) and 1 ms before it (expects an earlier value).
- **Bound** with `WINDOW=1m` and `WATERMARK=1m` (the demo setting) and the 10 s checkpoint interval: up to 60 s until the window ends, 60 s watermark delay, up to 10 s until the at-least-once Kafka sink flushes, up to 1 s consumer batch, and the push (0.12-0.20 s). **Target ≤ 150 s**; measured 105.4-125.4 s (§10.3).
- **With the default `WINDOW=5m`** (and `WATERMARK=1m`) the same sum gives up to 5 min + 1 min + 11 s: **expected ≤ 6.5 min**. This was not measured.
- **Per window**, the consumer logs `push_done − window_end` (the stream part without the window wait); target ≤ 75 s (watermark + checkpoint + batch).

## 6. Point-in-time tests (no leakage)

`make test-feast` runs `feature_repo/tests/test_point_in_time.py` in the Feast image against the lake (profile `features` up).

1. **Fixture test**, own Feast project `pit_test` in the same registry. Its tables are `lake.feast_test.versions`, `activity_batch` and `pushed`, created by the test. The test removes the tables, the project and its online keys afterwards.

   | Case (lesion, time) | Feature rows | Expected |
   |---|---|---|
   | L1 at t1 − 1 µs | L1: v = 1 at t1, v = 2 at t2 | null (nothing known yet) |
   | L1 at t1 | | 1 (inclusive) |
   | L1 between t1 and t2 | | 1 |
   | L1 at t2 − 1 µs | | 1 (the later version must not leak back) |
   | L1 at t2, and a year later | | 2 |
   | L2 at t3 | L2: v = 5 at t3 (`ingested_at` a), v = 6 at t3 (`ingested_at` a + 1 s) | 6 (tie-break on `created_timestamp`) |
   | L3 at t4 + 1 day − 1 s (view with TTL 1 day) | L3: n = 7 at t4 | 7 |
   | L3 at t4 + 1 day + 1 s | | null (expired by TTL) |

2. **Push, then retrieve in the same process.** The Spark session reads the empty push table. A retrieval for L1 at t1 − 1 µs returns null. Then a push with `to=ONLINE_AND_OFFLINE` of v = 0 at t0 < t1. After it, the same process gets 0 from the historical retrieval and 0 online, and the same Spark session counts 1 row.
3. **Lake test**, project `milk10k`, read only. It takes 200 random entity rows over gold lesions with more than one version, at five kinds of time: at a version, 1 µs before one, between versions, a day before the first, a day after the last. The expected values come from an independent Spark "as of" query on `lake.gold.lesion_features` (the latest row with `event_timestamp <= t`, ties by `ingested_at`). Four columns are compared; the test passes with 0 mismatches.
4. **Label check.** A training set built from 200 rows of `gold.image_labels` (with `diagnosis_1` and `is_malignant`) gets only `image_features__*` columns from Feast, and none of them is a label.

## 7. Services, profiles, ports, memory

| Service | Profiles | Port (host) | Limit | Measured peak | Notes |
|---|---|---|---:|---:|---|
| `valkey` | `features`, `freshen`, `orchestration` | **18610** → 6379 | 256 MB | 20 MiB (freshen demo) | no persistence, `requirepass` |
| `minio`, `catalog-db` | also `features`, `freshen` | 18110-18112 | as before | 234 + 63 MiB | offline store and registry |
| `feast-tools` | `features-jobs` (make targets, `run --rm`) | none | 3 GB | up to 1,031 MiB (a verify run) | apply, materialise, lookups, tests, verify |
| `feast-latency` | `features-jobs` | none | 1.5 GB (1 GB in the measured run) | 827 MiB | marker test (Spark driver for the offline check) |
| `feast-freshen` | `freshen-jobs` | none | 512 MB | 201 MiB | the consumer, no JVM |
| Kafka, registry, Connect, Flink, clinic-db, writer | also `freshen` | as in the stream stage | as before | §10.7 | |
| Feast feature server | not built | 18611 reserved | | | online lookups use the Python SDK; a feature server comes with serving |

Profile `features` is MinIO, the catalog database and Valkey. Profile `freshen` adds the stream stage (Kafka, registry, Connect, Flink, clinic-db). Trino, Spark (outside short jobs) and Airflow are off.

**Make targets:**

| Target | What it does |
|---|---|
| `feast-secrets`, `feast-registry-setup` | fill the three secrets in `.env`; create the registry role and database on a running `catalog-db` |
| `feast-image` | build the Feast image and tag it with the commit of its code |
| `feast-apply`, `feast-plan`, `feast-objects` | create the push table if it is missing, then apply and list; show what apply would change; list the objects |
| `feast-materialize` | the three gold views, up to now |
| `feast-online ENTITY=… ID=…` | online lookup; without `ID`, three sample keys |
| `test-feast` | the point-in-time tests (§6) |
| `freshen-start`, `freshen-stop`, `freshen-logs` | run, stop and read the consumer |
| `freshen-latency RUNS=3` | the marker test |
| `freshen-verify` | the topic against both stores |
| `freshen-restart-check`, `freshen-replay-check REPLAY=100` | stop and start the consumer; force a replay |
| `feast-compact`, `feast-snapshots` | upkeep of the push table; its snapshots, files and rows |

**Tests:**

- host tests `tests/test_feature_store.py` (8): wire-format decoding with a cached schema, the push frame's columns and types, naive timestamps as UTC, the latest window per lesion, URL quoting of the PyIceberg URI, no credential value in `feature_store.yaml`, the TTLs and sources of the definitions with no label among the features, and the `feast` group of the secrets tool;
- the point-in-time tests (§6), in the Feast image;
- the DAG tests: the order `gold → feast_materialize → snapshot_report`, the Feast image, the task's accounts, and no mounts.

## 8. Risks and fallbacks

| Risk | Effect | Fallback / state |
|---|---|---|
| The Spark offline store is marked "experimental, alpha" by Feast (runtime warnings) | behaviour can change between Feast releases | Feast pinned; the point-in-time tests run against the lake; the Parquet + DuckDB fallback (§2.2) |
| PyIceberg's SQL catalog and Iceberg's Java JDBC catalog (`jdbc.schema-version V1`) share one table | a PyIceberg commit could clash with a Spark commit | tried: a Spark `rewrite_data_files` and `expire_snapshots` ran while the consumer appended (§10.5); only the consumer and the upkeep target write `lake.stream.*` |
| One Iceberg commit per push batch | many small files and snapshots | `make feast-compact` (§5.2, §10.5) |
| `get_historical_features` on an `IcebergSource` scans the whole table into Arrow | memory grows with the stream table (no partition transform, §5.2) | for large training sets, read the stream table with `SparkSource(table=...)` instead (read only, refreshed: the catalog cache is off) |
| The freshen bound depends on later events to move the watermark | a quiet stream never closes the window | the writer runs during the demo; the source idle timeout (30 s) and the stated bound assume it |
| A password with URL-special characters | the PyIceberg URI breaks | `lake_env.py` quotes it (host test); the registry and Valkey strings are expanded by Feast without quoting, so `make feast-secrets` writes hex values |
| Valkey has no persistence | after a restart the online store is empty until the next materialise and the next pushes | materialise is part of every DAG run; the consumer pushes each new window |

## 9. Spike (throw-away, not committed)

A throw-away image (the Spark job image plus the Feast packages from a copy of the lock), MinIO and `catalog-db` of the lake stage, and a throw-away Valkey 9.2.2. Repository: entity `lesion`, feature view `lesion_features` over `lake.gold.lesion_features`, and a push source with an `IcebergSource` on `lake.spike.lesion_activity` (created with Spark, dropped after).

| Step | Result |
|---|---|
| `feast apply` | 2 feature views registered (file registry) |
| `get_historical_features` for `IL_0364539` (gold versions: 2018-08-14 00:00 with `max_diameter_mm` 9.8, 2026-12-19 04:12:42 UTC with 9.6) | at 2018-08-13 23:59:59 → null; at 2018-08-14 00:00 → 9.8; at 2020-01-01 → 9.8; at 2026-12-20 → 9.6: correct and inclusive |
| `materialize` of `lesion_features` into Valkey | the online value is 9.6 (the latest version) |
| push `to=ONLINE_AND_OFFLINE` (`n_examinations` 99) | first try failed: PyIceberg refuses nanosecond timestamps (`TypeError: Iceberg does not yet support 'ns' timestamp precision`); with `PYICEBERG_DOWNCAST_NS_TIMESTAMP_TO_US_ON_WRITE=true` the push took 0.81 s, the online value became 99, and a historical retrieval 1 s after the push returned 99 (1 s before: null) |
| the pushed row read by the lake | a fresh Spark session read it through the JDBC catalog; the table has one `append` snapshot with 1 added record. The Spark session that had read the table before the push still saw it empty (Spark's catalog cache), so a long-running Spark reader must refresh the table |
| push from a process without Spark | five pushes, 0.78 s cold, then 0.13-0.22 s; no Java process started; max RSS 266 MiB |
| memory (docker stats, about every 3 s) | the Feast + Spark container 1,157 MiB peak, MinIO 121 MiB, catalog-db 51 MiB, Valkey 7 MiB; total 1,333 MiB |

## 10. Results of the build

### 10.1 Apply

`make feast-apply` against the SQL registry: the push table was created (0 snapshots). Then `feast apply` registered:

- 3 entities: `image`, `lesion`, `patient`;
- 5 data sources: three `SparkSource`, the `IcebergSource` `stream_lesion_activity` and the `PushSource` `lesion_activity_push`;
- 4 feature views: `image_features`, `lesion_features`, `patient_features`, `lesion_activity`.

`feast plan` afterwards reports "No changes to infrastructure". It still lists the feature views as "Updated", with the same batch source text before and after: Feast compares the stored source's metadata too.

### 10.2 Materialise and online lookups

- **By hand.** `make feast-materialize` wrote the three gold views (whole range) in 9.4 s.
- **Lookups.** `make feast-online ENTITY=image|lesion|patient` returned values for three sample keys per view: `ISIC_0024306-08`, `IL_0000128`, `IL_0000732`, `IL_0000798`, and `PT_000001-03`. For the three patients, `sex` and `age_at_last_visit` are null in the online store, and they are null in gold too (about 1 % of gold rows).
- **Airflow.** The run `lake_batch` with `feast_materialize` succeeded with every task in the expected state. `upload_images` through `gold` and `snapshot_report` succeeded, and `prepare_faults` and `drop_faults` were skipped. In the Feast image `...-097eeb2`, the task materialised in 9.0 s and ran 15 s in all. Valkey had restarted empty with the orchestration stack, so this run filled it. The run before it (the scheduled run started by the unpause) also succeeded.
- **DAG tests:** `make test-dags`, 17 passed.

### 10.3 Freshen latency

`WINDOW=1m`, `WATERMARK=1m`, writer at 1 event/s, `make freshen-latency RUNS=3`:

| Run | Commit → online | Offline: window row, historical at `window_end` / 1 ms before |
|---|---:|---|
| 1 | 115.7 s | 1-minute window found; 99.9 / null |
| 2 | 105.4 s | found; 99.9 / null |
| 3 | 125.4 s | found; 99.9 / 3.2 |

Min 105.4 s, median 115.7 s, max 125.4 s: within the 150 s target. Offline checks 3 of 3.

Per batch, `push_done − window_end` was 62.9-77.3 s in normal operation. One batch at 77.3 s, during the first compaction, was above the 75 s target. A push of 50-68 windows took 0.12-0.20 s. The first push after a start took 1.04-1.07 s, and the backlog of 2,486 earlier windows went in batches of 500 at 0.15-0.16 s each.

A second series of 3 runs, taken for the screenshot: 88.6 s, 101.2 s, 109.1 s, offline checks 3/3.

### 10.4 Restart and replay

- **Restart** (`make freshen-restart-check`). The consumer was stopped for 90 s while the writer ran, then started.
  - It pushed the 122 waiting windows in its first batch, and lag was 0 on all three partitions.
  - `freshen-verify` then compared the topic with the stores. Online, all 1,552 lesions equal their latest window in the topic (0 mismatches). Offline, all 3,795 distinct windows of the topic are in the table.
  - A historical retrieval of 200 windows equals the as-of answer from the topic (0 mismatches).
  - A clean stop commits before leaving, so it caused no duplicate.
- **Replay** (`make freshen-replay-check`). With the consumer stopped, its offsets were moved back 100 records per partition, and the consumer was started again.
  - It pushed 350 windows in its first batch (the 300 replayed plus the new ones).
  - Online: 0 mismatches over 1,420 lesions, so the replay did not change the online state.
  - Offline: 3,477 rows for 3,177 distinct windows, so 300 duplicate rows.
  - Retrieval: 200 windows, 100 of them duplicated in the table, gave 0 mismatches.

### 10.5 Push table upkeep

| Moment | Snapshots | Data files | Rows |
|---|---:|---:|---:|
| after about 17 minutes of the demo | 21 | 21 | 3,741 |
| first `feast-compact`: `rewrite_data_files` done, while the consumer kept appending | 23 | 2 | 3,795 |
| before the second `feast-compact EXPIRE_MINUTES=0` | 24 | 3 | 3,853 |
| after it (3 files rewritten into 1; manifest lists of 20 snapshots removed; 5 snapshots kept) | 5 | 1 | 3,853 |

The first attempt's `expire_snapshots` failed: a procedure argument must be a literal, and the cutoff is now computed in Python. `freshen-verify` after the upkeep passed with 0 mismatches.

### 10.6 Point-in-time tests

`make test-feast`: 4 passed, about 24 s. The final code ran three times in a row; numbers from the last run.

- **Fixture test:** all nine cases of §6 as expected.
- **Push in the same process:** before the push, null. After it, 0.0 historical and 0.0 online, and the same Spark session counts 1 row.
- **Lake test:** 200 entity rows over 194 lesions. By kind: 43 at a version, 31 at 1 µs before one, 37 between versions, 38 a day before the first, 51 a day after the last. 54 rows are expected null (before the first version); **0 mismatches**. The first run, before the two Airflow runs added gold versions, drew 200 rows over 190 lesions, also with 0 mismatches.
- **Label check:** 200 rows, 25 feature columns, all `image_features__*`, with the labels only from `gold.image_labels`.
- **Built: cleanup of the test project.** The second run first failed in `apply` with a duplicate key in `feature_view_version_history`. Feast 0.69.0's `SqlRegistry.delete_project` deletes the project's rows from every registry table except that one. The fixture now also deletes those rows, before and after the tests. Afterwards the registry holds only project `milk10k`, and no `pit_test` rows are left.

### 10.7 Memory

**Freshen demo:** `docker stats` every 3 s for 900 s, 176 samples, covering the latency runs, the restart and the replay. Peak per service:

| Service | Peak MiB | Limit MiB |
|---|---:|---:|
| flink-taskmanager | 689 | 2,048 |
| connect | 638 | 1,280 |
| kafka | 552 | 768 |
| flink-jobmanager | 352 | 1,024 |
| schema-registry | 320 | 512 |
| minio | 234 | 1,024 |
| feast-freshen (consumer) | 201 | 512 |
| catalog-db | 63 | 256 |
| clinic-db | 40 | 256 |
| clinic-writer | 35 | 256 |
| valkey | 20 | 256 |
| one check container (`feast-tools` verify, or `feast-latency`) | 1,031 / 827 | 3,072 / 1,024 |

The services of the demo sum to 3,144 MiB at their peaks. The largest total in one sample was **3,927 MiB**, with a check container running. Both are within the 5 GB budget; the estimate was about 4,170 MiB. The `feast-latency` limit was 1 GB in this run (81 % used) and is now 1.5 GB.

**Airflow run with `feast_materialize`** (orchestration profile with Valkey; every 3 s over 1,200 s, 227 samples, two complete runs): the `feast_materialize` job container peaked at 868 MiB of its 3 GB limit, and Valkey at 16 MiB. The other job peaks were silver 2,013 MiB, gold 1,330 MiB and the GX gate 1,118 MiB. Airflow's scheduler peaked at 625 MiB. The largest total in one sample was **3,472 MiB**, during silver. The pool `spark` keeps one job container at a time, so the Feast task replaces a job of similar size and adds only Valkey to the stack.

## 11. Decisions

| # | Question | Decision |
|---|---|---|
| 1 | Registry | SQL registry in its own database on `catalog-db`, own role with least privilege (§3.4) |
| 2 | TTL of `lesion_activity` | 1 day |
| 3 | Freshen demo window | `WINDOW=1m`, target ≤ 150 s end to end; with the default 5-minute window ≤ 6.5 min expected (§5.3) |
| 4 | Patient visits | lesions only; a `patient_activity` view from `stream.patient-visits` is in the backlog (§3.2) |
| 5 | Image | one Feast image built FROM the Spark job image, for materialise, the tests and the consumer (which never starts a JVM); the Spark job image is unchanged |
| 6 | Online store | Feast redis online store, served by Valkey 9.2.2 (Redis-compatible, BSD-3) |

## 12. Open for the cloud deployment

- **Image size.** The Feast image was 3.9 GB because it was built on the Spark job image. It now starts from a Java 17 runtime with the Spark install copied from the pinned Spark image: 2.67 GB on disk, 912 MB compressed (was 1.32 GB). The point-in-time tests, materialise and the freshen latency test pass on it. The venv still holds the project's packages that the Feast code does not import (GX, SciPy: about 0.2 GB); a narrower export is left open.
- **Push-table upkeep.** `feast-compact` runs by hand after a demo here; on GKE it becomes a daily job (§5.2).
- **Credentials of the Feast task on Kubernetes.** The registry and Valkey accounts reach the Docker task from `.env`; how they reach a KubernetesPodOperator task (Secret and its mounting) is not decided (§4).
- **Online store persistence.** Valkey keeps no data across restarts, so the online store is empty until `feast-materialize` runs. To decide and document: persistence (AOF or RDB on a volume), or an ephemeral store with a materialise on start. Note that a materialise rebuilds only the gold views; `lesion_activity` comes back only from new pushes or a replay of the topic.
