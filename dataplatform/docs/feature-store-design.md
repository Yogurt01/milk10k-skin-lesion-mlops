# Feature store design: Feast

Feast serves the gold feature tables. Point-in-time training sets come from the Iceberg tables of the lake (offline store), and the latest values come from a Valkey server (online store, Redis protocol). A Kafka consumer pushes the stream windows of `stream.lesion-activity` into both stores. Versions and sources: [versions.md](versions.md), section "Feature store stage". Ports: [ports.md](ports.md). Earlier stages: [lake-design.md](lake-design.md) §5 (entity keys, `event_timestamp`), [batch-design.md](batch-design.md) §4 (gold tables), [stream-design.md](stream-design.md) §6-§7 (registry, window outputs), [orchestration-design.md](orchestration-design.md) §3.4 and §4.1 (task factory, the place of the materialise task).

Memory budget: about 5 GB. The freshen demo runs the stream stage, MinIO, the catalog database and Valkey together; Trino, Spark (outside short jobs) and Airflow stay off then (§7).

This note is the design; nothing in it is built yet. Results of the spike are in §9.

## 1. Choices at a glance

| Question | Choice | Why (short) |
|---|---|---|
| Feast | **0.69.0** with the `spark` and `redis` extras, in the existing uv project (own dependency group) | the newest stable release; it locks without moving any existing pin (versions.md) |
| Offline store | **Spark offline store**: gold views read the Iceberg tables through the lake's JDBC catalog (`SparkSource(table=...)`); the push target is an **`IcebergSource`** on the same catalog (`catalog_type: sql`) | the only option that does point-in-time joins on the lake tables in place and can also append pushed rows to them (§2) |
| Online store | **Valkey 9.2.2** as Feast store type `redis` | the Redis protocol under BSD-3; Redis 8 is RSALv2/SSPLv1/AGPLv3 (versions.md) |
| Registry | **SQL registry** in its own database `feast_registry` on the existing `catalog-db` | several processes (apply, the Airflow task, the consumer, tests) share one registry, and concurrent writes are safe; no extra container (§3.4) |
| Where Feast runs | a **Feast image** = the Spark job image plus the Feast packages (without the PyPI `pyspark`) | the Spark offline store needs the same Spark, Iceberg jars and catalog settings as the jobs |
| Materialise | an Airflow task `feast_materialize` between `gold` and `snapshot_report`, built by the same factory with the Feast image | §4 |
| Freshen job | a small **Python consumer** (confluent-kafka + fastavro, schemas by id from Apicurio) that calls `push(to=ONLINE_AND_OFFLINE)` | no JVM: the spike pushed to both stores from a 266 MiB process (§5) |

## 2. Offline store

### 2.1 Options

The lake keeps every gold table in Iceberg with a JDBC catalog on PostgreSQL (`catalog-db`). The criteria, in order: (1) the store supports `offline_write_batch`, so that a push can reach it; (2) correct point-in-time joins on the gold tables; (3) memory; (4) it works on GKE later; (5) no second copy of the data.

| Option | (1) offline write | (2) point-in-time joins | (3) memory | (4) GKE | (5) one copy |
|---|---|---|---|---|---|
| **Spark offline store + `SparkSource(table=...)`** for gold, **`IcebergSource(catalog_type="sql")`** for the push target | **yes**, for `IcebergSource` (PyIceberg `append`, no JVM). For `SparkSource` only with `path`, not with `table` or `query` (`NotImplementedError` in 0.69.0) | **yes**, Spark SQL over the Iceberg tables (checked in the spike) | a local Spark driver for retrievals and materialise: 1,157 MiB peak in the spike (`local[2]`, 1 GB driver); the push needs no JVM | the same image and catalog; Spark local in a pod, or the Spark Operator | **yes**: reads and writes the lake tables in place |
| Trino offline store (contrib) | **no** `offline_write_batch` in 0.69.0 | yes, through Trino's Iceberg connector | Trino needs about 1-1.5 GB more and is off in this stage | Trino on GKE is not planned | yes |
| `IcebergSource` for all views (Spark store) | yes | yes, but each retrieval scans the **whole** table through PyIceberg into Arrow and then into Spark (`_register_iceberg_temp_view`) | grows with the table size: fine for 11,586 image rows, not for the full data set | yes | yes |
| Iceberg REST catalog + `IcebergSource(catalog_type="rest")` | yes | as above | as above, plus a REST catalog service | a REST catalog would have to be added | yes, but the catalog would change (JDBC → REST, a migration of the lake) |
| Parquet export of gold + file or DuckDB offline store | yes (file and DuckDB stores write Parquet) | yes | small (no JVM) | the export lives in object storage | **no**: a second copy that has to be refreshed after every gold run, and pushed rows land in the copy, not in the lake |

### 2.2 Recommendation

**Spark offline store.** Gold feature views read `lake.gold.*` with `SparkSource(table=...)`. The stream feature view has a `PushSource` whose batch source is an `IcebergSource` on the same JDBC catalog, so a push appends rows to an Iceberg table of the lake (`lake.stream.lesion_activity`), which Spark, Trino and Feast's own retrievals read. The Spark session of the store gets the catalog settings from the image's `spark-defaults.conf` and the database account from the environment (`${CATALOG_DB_USER}` in `feature_store.yaml`, which Feast expands with `os.path.expandvars`). PyIceberg takes its catalog URI and S3 keys from `PYICEBERG_CATALOG__LAKE__*` variables, so no credential is stored in the registry.

**Fallback:** Parquet export of gold into MinIO with the DuckDB offline store and a Parquet push target. It drops the JVM but makes a second copy (criterion 5).

## 3. Entities, feature views, timestamps, registry

### 3.1 Entities

| Entity | Join key | Source of keys |
|---|---|---|
| `image` | `isic_id` | `gold.image_features`, `gold.image_labels` |
| `lesion` | `lesion_id` | `gold.lesion_features`, `stream.lesion-activity` |
| `patient` | `patient_id` (synthetic clinic data) | `gold.patient_features` |

### 3.2 Feature views

| Feature view | Source | Features (summary) | TTL | Online |
|---|---|---|---|---|
| `image_features` | `lake.gold.image_features` (`SparkSource`) | metadata (`age_approx`, `sex`, `anatom_site_general`, `diagnosis_confirm_type`, size), image statistics, clinic columns; `lesion_id` and `patient_id` stay attributes, not features | none (0: a version holds until the next one) | yes |
| `lesion_features` | `lake.gold.lesion_features` | counts, site, means of the image statistics, `max_diameter_mm`, `any_bleeding`, `any_itch`, `days_followed`, `n_metadata_conflicts` | none | yes |
| `patient_features` | `lake.gold.patient_features` | `n_lesions`, `n_visits`, `age_at_last_visit`, `fitzpatrick_skin_type`, `days_since_first_visit` | none | yes |
| `lesion_activity` (stream view) | `PushSource` `lesion_activity_push`, batch source `lake.stream.lesion_activity` (`IcebergSource`) | `n_examinations`, `n_first_examinations`, `n_reexaminations`, `max_diameter_mm`, `any_bleeding` of the last closed window | 1 day (activity older than a day is treated as missing) | yes |

`gold.image_labels` is not a feature view. A training set starts from it: its rows (`isic_id`, `event_timestamp`, the labels) are the entity rows of `get_historical_features`, so a label can never come from a feature view. Retrievals use `full_feature_names=True`, because `max_diameter_mm` exists in two views.

### 3.3 Timestamps

The lake convention (lake-design §5) maps directly: `event_timestamp` is the Feast `timestamp_field` (when the fact became true at the source, UTC) and `ingested_at` is the `created_timestamp_column` (tie-break when two rows share an `event_timestamp`). Gold is insert-only and versioned, so every version stays readable and the point-in-time join picks, per entity row, the latest version with `event_timestamp <= ` the row's timestamp (inclusive, as the spike showed). For the stream view `event_timestamp = window_end` (stream-design §7): a window's features hold from its end.

Two details found in the spike. `max_diameter_mm` is `decimal(4,1)` in gold and comes back as Python `Decimal` from the offline store; the Feast schema declares `Float64` and the training-set export casts it. Pushed timestamps are nanoseconds in pandas; PyIceberg 0.12.0 refuses them unless `PYICEBERG_DOWNCAST_NS_TIMESTAMP_TO_US_ON_WRITE=true` is set (the lake stores microseconds anyway).

### 3.4 Registry

`registry_type: sql` with `path: postgresql+psycopg://…/feast_registry`, a database on `catalog-db` with its own role `feast` (`FEAST_REGISTRY_DB_USER` / `FEAST_REGISTRY_DB_PASSWORD` in `.env`, created by the catalog database's init script). `cache_ttl_seconds: 60` for the long-running consumer. The repository definitions live in `dataplatform/feature_repo/` (`feature_store.yaml`, one Python file per entity group). The spike used a file registry; the SQL registry is not tried yet (§10).

## 4. Online store and materialise

**Valkey** (`valkey` service, `--save "" --appendonly no`: the online store is a cache that `materialize` and the stream rebuild; a password from `VALKEY_PASSWORD` with `requirepass`). Feast's `connection_string` is `valkey:6379,password=${VALKEY_PASSWORD}`. Online keys are written by `materialize` for the three gold views and by the push for `lesion_activity`.

**Airflow task.** `feast_materialize = lake_job("feast_materialize", ["python", "/opt/dataplatform/feature_repo/materialize.py"], image=FEAST_IMAGE)` between `gold` and `snapshot_report`, in the `spark` pool (it starts a local Spark driver). It runs `materialize_incremental(end_date=<run start>)` for `image_features`, `lesion_features` and `patient_features`; Feast keeps the last materialised interval in the registry, so a re-run on unchanged gold writes nothing new. The task factory gains an optional `image` argument; the KubernetesPodOperator branch takes it the same way. `feast apply` is not a DAG task: it changes definitions, so it runs from a make target (and in CI as a dry run, `feast plan`).

## 5. Freshen job

### 5.1 Options

| Option | How | Against |
|---|---|---|
| **Python consumer** (chosen) | confluent-kafka consumer of `stream.lesion-activity`, Avro decoded with fastavro and the writer schema fetched by id from Apicurio (`/apis/ccompat/v7/schemas/ids/<id>`, cached), then `store.push("lesion_activity_push", df, to=ONLINE_AND_OFFLINE)` | one more small container |
| Feast `KafkaSource` + Spark streaming processor | Feast's stream feature view reads Kafka itself | Spark Structured Streaming in a JVM (about 1-1.5 GB) running all the time; the Confluent wire format (magic byte + schema id) is not Feast's `AvroFormat` |
| Flink sink calling the Feast feature server `/push` | a PyFlink sink with HTTP calls | needs the feature server running (another service) and HTTP calls inside a Flink operator; at-least-once retries are harder to reason about |
| Push to the online store only | the course lab's way | the stage asks for both stores |

### 5.2 Consumer

- Group `feast-freshen`, `enable.auto.commit=false`; poll up to 500 records or 1 s, decode, build one DataFrame, **one push per batch**, then commit the offsets. A crash before the commit replays the batch (at-least-once).
- Idempotent replays. Online, Feast's Redis store skips a row whose event time is not newer than the stored one (`redis.py`: "Skip only if older OR exact same instant"), so a replayed window changes nothing. Offline, a replay appends the same rows again (same `lesion_id`, `window_end`, values and `record_hash`). The point-in-time join returns the same values, because the duplicates are equal; the evidence counts distinct `(lesion_id, window_end, record_hash)` against the rows to show it.
- Columns written to `lake.stream.lesion_activity`: the Flink output (stream-design §7: `lesion_id`, `window_start`, `window_end`, the five features, `event_timestamp`, `ingest_run_id`, `record_hash`) plus `ingested_at` = the consumer's write time (the lake convention: when the row reached the lake). The table is created by a Spark DDL job before the first push, partitioned by `days(event_timestamp)`.
- Each push is one Iceberg commit. With windows of 1-5 minutes and a few hundred lesions that is a commit per poll batch, not per record; `expire_snapshots` and `rewrite_data_files` run from a make target (and later from the DAG).
- Restart: offsets are in Kafka, so a restarted consumer continues after the last committed batch; the evidence shows a restart in the middle of a demo with no gap and no change of online values.

### 5.3 "Within a stated time"

The path: the writer commits an observation in clinic-db → Debezium → `cdc.clinic.lesion_observations` → Flink closes the 1-minute window when the watermark passes its end → `stream.lesion-activity` → consumer → Valkey.

- **Marker test** (`make freshen-latency`): insert one observation with a marker value (`diameter_mm` 99.9, a lesion chosen for the test) through the clinic owner account, keep the writer running at 1 event/s (the watermark needs later events), and poll `get_online_features` every 200 ms until `max_diameter_mm` is 99.9. Measured: `T_online − T_commit` (commit time from Debezium's `source.ts_ms`). The same test then reads the offline store with `get_historical_features` at `window_end` and expects 99.9.
- **Bound** with `WINDOW=1m`, `WATERMARK=1m` and the 10 s checkpoint interval: up to 1 min until the window ends, 1 min watermark delay, up to 10 s until the at-least-once Kafka sink flushes, up to 1 s consumer batch, and the push itself (0.13-0.22 s warm, 0.78 s cold in the spike): **target ≤ 150 s**, typically 60-130 s depending on where in the window the event falls. With the default `WINDOW=5m` the target becomes ≤ 6.5 min.
- **Per window**, for every pushed window the consumer logs `push_done − window_end` (the stream part without the window wait); target ≤ 75 s (watermark + checkpoint + batch).

## 6. Point-in-time test (no leakage)

Two tests, both run in the Feast image against the lake.

**Fixture test** on a throw-away namespace `lake.feast_test` (created and dropped by the test):

| Entity row (`lesion_id`, time) | Feature rows in the table | Expected |
|---|---|---|
| L1 at t1 − 1 µs | L1: v = 1 at t1, v = 2 at t2 | null (nothing known yet) |
| L1 at t1 | | 1 (inclusive) |
| L1 between t1 and t2 | | 1 |
| L1 at t2 − 1 µs | | 1 (the later version must not leak back) |
| L1 at t2 and after | | 2 |
| L2 at t3 | L2: v = 5 at t3 with `ingested_at` a, v = 6 at t3 with `ingested_at` a + 1 s | 6 (tie-break on `created_timestamp`) |
| L3 at t4 + 1 day + 1 s (stream view, TTL 1 day) | L3: n = 7 at t4 | null (expired by TTL) |
| L1 at t1 − 1 µs, pushed later with `event_timestamp` t0 < t1 | a push of v = 0 at t0 after the table was read once | 0 (a pushed row is visible to later retrievals) |

**Lake test** on the real gold tables: 200 random entity rows over lesions with more than one version (the spike found such lesions, e.g. `IL_0364539` with versions at 2018-08-14 00:00 and 2026-12-19 04:12:42 UTC), at random times between and around their versions. Expected values come from an independent Spark "as of" query (`max(event_timestamp) <= t` per row); the test passes with 0 mismatches. A third check: the training set built from `gold.image_labels` has only the label columns from that table, and no feature column whose name starts with `diagnosis`.

## 7. Services, profiles, ports, memory

| Service | Profiles | Port (host) | Limit | Expected | Notes |
|---|---|---|---:|---:|---|
| `valkey` | `features`, `orchestration`, `freshen` | **18610** → 6379 | 256 MB | 7 MiB in the spike; a few tens of MiB with all views materialised | no persistence, `requirepass` |
| `minio`, `catalog-db` | add `features`, `freshen` | 18110-18112 | as now | 121 + 51 MiB in the spike | offline store and registry |
| `feast-tools` | `features` (run by make targets) | none | 3 GB | 1,157 MiB in the spike | Feast image: apply, materialise, retrievals, tests |
| `feast-freshen` | `freshen` | none | 512 MB | 266 MiB RSS in the spike (push only) | the consumer |
| Kafka, registry, Connect, Flink, clinic-db, writer | add `freshen` | as in the stream stage | as now | 3,471 MiB measured in the stream stage | |
| Feast feature server | not built | 18611 reserved | | | the online lookups use the Python SDK; a feature server comes with serving in phase 3 |

**Freshen demo** (`make up PROFILE=freshen`): stream stage 3,471 MiB (measured) + MinIO about 300 MiB + catalog-db about 50 MiB + Valkey about 50 MiB + consumer about 300 MiB ≈ **4,170 MiB (4.1 GiB) expected peak**, within the 5 GB budget; Trino, Spark and Airflow off. `feast apply` and the first materialise run before, in the `features` profile (1,333 MiB measured in the spike with MinIO, the catalog database and Valkey). The Airflow run with `feast_materialize` adds Valkey (256 MB limit) to the orchestration stack; the task's Spark driver replaces a job container of similar size (gold peaked at 1,370 MiB).

**Make targets** (planned): `feast-image`, `feast-apply`, `feast-plan`, `feast-materialize`, `feast-online ENTITY=… ID=…`, `feast-training-set`, `test-feast` (fixture and lake tests in the Feast image), `freshen-up` / `freshen-down`, `freshen-latency`, `freshen-restart-check`, `feast-compact`, and `stats` as before.

**Tests:** host tests for the consumer's decoding and batching (Avro wire bytes from fixtures, no Kafka), for the push DataFrame's columns and types, and for the latency bookkeeping; the two point-in-time tests (§6) in the Feast image; the DAG test gains the `feast_materialize` task (order, image, pool).

**Evidence and screenshot commands** (for the README):

| Evidence | Command |
|---|---|
| `feast apply` output and the registry listing | `make -C dataplatform feast-apply`, then `make -C dataplatform feast-plan` (no changes) |
| online lookup of sample entities | `make -C dataplatform feast-online ENTITY=lesion ID=IL_0364539` (and one image, one patient) |
| Airflow run with `feast_materialize` | Airflow UI → Dags → `lake_batch` → a successful run → Graph |
| freshen latency | `make -C dataplatform freshen-latency` (terminal: commit time, online time, the difference, the offline check) |
| point-in-time test | `make -C dataplatform test-feast` (terminal: the fixture table and 0 mismatches of the lake test) |
| restart | `make -C dataplatform freshen-restart-check` |

Terminal shots use a clean prompt (`PS1='$ '` in bash, `PROMPT='$ '` in zsh).

## 8. Risks and fallbacks

| Risk | Effect | Fallback |
|---|---|---|
| The Spark offline store is marked "experimental, alpha" by Feast (runtime warnings) | behaviour can change between Feast releases | Feast pinned; the point-in-time tests run in CI; the Parquet + DuckDB fallback (§2.2) |
| PyIceberg's SQL catalog and Iceberg's Java JDBC catalog (`jdbc.schema-version V1`) share one table | a PyIceberg commit could clash with a Spark commit | the spike's PyIceberg append was read by a fresh Spark session; a Spark commit to the same table while the consumer runs is tried in Part B; only the consumer writes `lake.stream.*` |
| One Iceberg commit per push batch | many small files and snapshots | batching per poll (§5.2) and a compaction target |
| `get_historical_features` on an `IcebergSource` scans the whole table into Arrow | memory grows with the stream table | partition by day and expire old snapshots; for large training sets the stream table is read with `SparkSource(path=..., table_format=Iceberg)` instead (read only) |
| Freshen bound depends on later events to move the watermark | a quiet stream never closes the window | the writer runs during the demo; the source idle timeout (30 s) and the stated bound assume it |
| The SQL registry is not tried yet | `feast apply` from several processes might behave differently | a file registry in MinIO (`s3://feast/registry.pb`) |
| A password with URL-special characters breaks the PyIceberg URI | the consumer cannot reach the catalog | the URI is built in code with URL quoting, not in Compose |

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

## 10. Open questions

1. Registry: SQL registry on `catalog-db` (own database and role), or a file registry in MinIO? The SQL registry is safe for concurrent writers and matches the course's PostgreSQL + Redis + Kafka set; the file registry needs no new database role.
2. TTL of the stream view `lesion_activity`: 1 day as proposed, or shorter (for example 1 hour) so that a quiet lesion shows no activity sooner?
3. Freshen demo window: `WINDOW=1m` with the target ≤ 150 s, or the stream stage's default `5m` (≤ 6.5 min)?
4. Also push `stream.patient-visits` into a `patient_activity` view, or keep the freshen job to lesions only?
5. The Feast image as a separate image (Spark job image plus about 280 MB), or the Feast packages inside the Spark job image (one image, every job image larger)?
