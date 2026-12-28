# Data platform (phase 2)

Skin-lesion data platform that feeds the MILK10k model: object storage and lakehouse tables, batch and stream processing, orchestration and a feature store. Everything of phase 2 lives in this folder; the phase 1 API, tests and CI are not touched.

Work in progress: the folders below are placeholders that fill up stage by stage.

## Layout

| Folder | Purpose |
|---|---|
| `compose/` | Compose file of the local stack (project name `milk10k-data`) |
| `ingest/` | Download and manifest scripts for the sample data |
| `spark/`, `flink/` | Batch and stream jobs |
| `airflow/dags/` | Orchestration DAGs |
| `quality/` | Data validation suites |
| `feature_repo/` | Feature store definitions |
| `deploy/` | Cloud deployment (Helm values, Terraform) |
| `docs/` | Documentation; `docs/ports.md` lists the host ports |
| `tests/` | Phase 2 tests (kept apart from the phase 1 `tests/` folder) |

## Running the local stack

One stage stack runs at a time (laptop memory). Each stage is a Compose profile:

| Profile | Stage |
|---|---|
| `lake` | object storage, table catalog, SQL engine |
| `batch` | batch processing and its sources |
| `stream` | change data capture, Kafka, stream processing |
| `orchestration` | Airflow |
| `features` | feature store: registry, offline store (the lake) and the online store (Valkey) |
| `freshen` | the stream stage plus the feature store, for the freshen demo |

From the repository root:

```bash
make -C dataplatform help                  # list the targets
make -C dataplatform config                # validate the Compose file (starts nothing, prints no secrets)
make -C dataplatform up PROFILE=lake       # start the services of one profile
make -C dataplatform status                # show the project's containers
make -C dataplatform down PROFILE=lake     # stop and remove them (volumes are kept)
```

All targets use the Compose project name `milk10k-data`, so they never touch the phase 1 stack (`milk10k`). `PROFILE` must be one of the names above. Settings come from `dataplatform/.env`, created from `dataplatform/.env.example`; host ports are in [docs/ports.md](docs/ports.md).

Profile `lake` has its services (MinIO, the Iceberg catalog database, Trino; Spark jobs run on demand); profile `batch` is `lake` plus `clinic-db`; profile `stream` is Kafka, the schema registry, Debezium Connect, `clinic-db` and a Flink session cluster (the writer and the tools are in `stream-jobs` and are started by make targets); profile `orchestration` is Airflow with MinIO, the catalog database, `clinic-db` and Valkey (no Trino, Kafka or Flink); profile `features` is MinIO, the catalog database and Valkey (the Feast tools run on demand); profile `freshen` is `stream` plus MinIO, the catalog database and Valkey (the freshen consumer is started by a make target). Designs: [docs/lake-design.md](docs/lake-design.md), [docs/batch-design.md](docs/batch-design.md), [docs/stream-design.md](docs/stream-design.md), [docs/orchestration-design.md](docs/orchestration-design.md), [docs/feature-store-design.md](docs/feature-store-design.md); the GKE block, being built: [docs/gke-design.md](docs/gke-design.md), [docs/data-plan.md](docs/data-plan.md), the runbook [docs/gke-runbook.md](docs/gke-runbook.md) and the cost log [docs/gke-sessions.md](docs/gke-sessions.md); [docs/extensions-design.md](docs/extensions-design.md) (built: [drift view](docs/drift-view.md), [training-set lineage](docs/training-set-lineage.md), [image scan](docs/image-scan.md)); versions: [docs/versions.md](docs/versions.md).

## Lake: MinIO + Iceberg + Trino

A lakehouse on the local sample: the raw images in MinIO, two bronze Iceberg tables written by Spark, queried with Trino. Spark and Trino share one Iceberg JDBC catalog (`lake`) on PostgreSQL.

### Run it on the sample

Prerequisites: the sample is downloaded (section [Data](#data)) and `dataplatform/.env` has `DP_DATA_DIR` and the six lake credentials of `.env.example` (URL-safe values, e.g. `openssl rand -hex 24`).

```bash
make -C dataplatform up PROFILE=lake      # start MinIO, buckets + user, catalog database, Trino; waits until healthy
make -C dataplatform ingest               # upload the images to MinIO, then write the bronze tables (re-runnable)
make -C dataplatform down PROFILE=lake    # stop and remove the containers (data volumes are kept)
```

The first `ingest` builds the Spark job image (`make -C dataplatform spark-image` does it explicitly) and takes about 1 minute on the sample (upload 44 s, bronze 17 s). A second `ingest` uploads 0 objects, writes 0 rows and creates no new snapshot.

| Service | Host port | Notes |
|---|---|---|
| MinIO S3 API / console | 18110 / 18111 | Chainguard image pinned by digest, runs as UID 65532; buckets `raw` (images, package files) and `lakehouse` (Iceberg warehouse) |
| `minio-init` (one-shot) | none | creates the buckets, the policy `lake-readwrite` and the user `lake`; Trino, Spark and the upload use only `lake`, the root account only this step |
| Iceberg catalog database (PostgreSQL 18.7) | 18112 | JDBC catalog tables, schema V1 |
| Trino 484 | 18113 | catalog `lake`, heap capped at 1.5 GB |
| Spark 4.1.4 job image (on demand) | none | Iceberg 1.12.0; never started by `up` (profile `lake-jobs`) |

Memory on the sample (`docker stats --no-stream`): about 0.9 GiB idle (Trino 761 MiB, MinIO 125 MiB, catalog 19 MiB); peak 2.5 GiB during the bronze job (Spark 1.1 GiB, Trino 0.9 GiB, MinIO 0.4 GiB).

### Tables

| Table | Rows (sample) | Partitioned by | Source |
|---|---:|---|---|
| `lake.bronze.isic_image_objects` | 10,015 | `dataset_id` | `manifest.csv`: object key, URI `s3://raw/...`, bytes, sha256, licence, attribution |
| `lake.bronze.isic_metadata` | 10,015 | `dataset_id`, `diagnosis_1` | ISIC metadata CSV: age, sex, site, diagnosis levels, ... |

Every bronze row carries the entity keys `isic_id`, `lesion_id`, `patient_id` (NULL on the sample) and `event_timestamp` (UTC): the release instant of its dataset, read from [ingest/dataset_releases.csv](ingest/dataset_releases.csv) (sample: 2018-08-14, the HAM10000 data descriptor). Lineage: `ingested_at`, `ingest_run_id`, `source_file`, `source_file_sha256`, `source_package_sha256`, `record_hash`. The convention is in [docs/lake-design.md](docs/lake-design.md) section 5.

### Queries and other targets

```bash
make -C dataplatform queries                               # the three saved queries (trino/queries/)
make -C dataplatform query Q=02_diagnosis_distribution     # one of them
make -C dataplatform trino-shell                           # Trino CLI on catalog lake
make -C dataplatform lake-ls                               # buckets, sizes, objects, bronze files (mc, as user lake)
make -C dataplatform catalog-check                         # Spark and Trino create and read each other's table
make -C dataplatform upload                                # only the upload step of ingest
make -C dataplatform bronze                                # only the bronze step of ingest
```

`lake.smoke` (tables `created_by_spark`, `created_by_trino`) is **test-only**: written by `catalog-check`, never read by the saved queries or later stages.

### Screenshot commands

With the lake profile up and the ingest done, from the repository root:

| Screenshot | Command |
|---|---|
| MinIO bucket listing | `make -C dataplatform lake-ls` |
| Trino query | `make -C dataplatform query Q=01_images_per_dataset` (also `02_diagnosis_distribution`, `03_licence_summary`) |
| Table DDL | `make -C dataplatform trino-check C=bronze_ddl` |
| Snapshot list | `make -C dataplatform trino-check C=bronze_snapshots` |
| Partitions (optional) | `make -C dataplatform trino-check C=bronze_partitions` |
| MinIO console | <http://127.0.0.1:18111>, log in as user `lake` with its secret from `.env`; lists both buckets (screenshots below) |

### Evidence (stage S1)

| Rubric item | Evidence |
|---|---|
| MinIO | `compose/compose.yaml` (services `minio`, `minio-init`), `minio/init.sh`, `minio/lake-policy.json`; `make -C dataplatform lake-ls` |
| Trino | `trino/etc/catalog/lake.properties`, saved queries in `trino/queries/`; `make -C dataplatform queries` |
| Table format (Iceberg) | bronze DDL in `spark/jobs/bronze_isic.py`; snapshot list; partition pruning in [docs/partition-pruning.md](docs/partition-pruning.md) (1 of 3 files read for `diagnosis_1 = 'Malignant'`) |
| Shared catalog | `make -C dataplatform catalog-check`; catalog DDL `catalog-db/initdb/01-iceberg-jdbc-catalog-v1.sql` |
| Idempotent ingest | second `make -C dataplatform ingest`: `uploaded 0`, `merge skipped`, same snapshot ids |

Screenshots (taken 2026-12-17 on the sample; commands in "Screenshot commands" above):

| What | Screenshot |
|---|---|
| Bucket listing with `mc` (as user `lake`) | [lake-minio-buckets.png](docs/images/lake-minio-buckets.png) |
| MinIO console after login: buckets and images in `raw` | [lake-minio-console.png](docs/images/lake-minio-console.png) |
| MinIO console: Iceberg table folders (`data/`, `metadata/`) | [lake-minio-console-warehouse.png](docs/images/lake-minio-console-warehouse.png) |
| MinIO console: both bronze tables | [lake-minio-console-bronze.png](docs/images/lake-minio-console-bronze.png) |
| Saved query, images per dataset | [lake-trino-query-dataset.png](docs/images/lake-trino-query-dataset.png) |
| Saved query, diagnosis distribution | [lake-trino-query-diagnosis.png](docs/images/lake-trino-query-diagnosis.png) |
| Saved query, licence summary | [lake-trino-query-licence.png](docs/images/lake-trino-query-licence.png) |
| Bronze table DDL (`SHOW CREATE TABLE`) | [lake-bronze-ddl.png](docs/images/lake-bronze-ddl.png) |
| Bronze snapshot list | [lake-bronze-snapshots.png](docs/images/lake-bronze-snapshots.png) |

## Batch and data quality: Spark + clinic-db + GX

Bronze becomes cleaned, deduplicated **silver** tables, joined with a small outpatient database (`clinic-db`, PostgreSQL, read over JDBC), then versioned **gold** feature tables keyed by entity and `event_timestamp`. Great Expectations (GX Core) validates silver. Design and as-built notes: [docs/batch-design.md](docs/batch-design.md).

**clinic-db is SYNTHETIC.** Its patients, visits and observations are generated by a fixed-seed script ([clinic/seed.py](clinic/seed.py)) around the real ISIC image and lesion ids: no real patient data and no medical signal. Every clinic table and column says so (`data_origin = 'synthetic'`).

### Run it on the sample

Prerequisites: the lake stage has run (bronze tables exist), and `dataplatform/.env` also has `CLINIC_DB_USER`, `CLINIC_DB_PASSWORD`, `CLINIC_READER_USER`, `CLINIC_READER_PASSWORD` and `DP_REPORTS_DIR` (a folder **outside** the repository for GX reports and run summaries; see `.env.example`). Every Spark job run mounts `DP_REPORTS_DIR`, so it must be set for the lake targets too. The job containers run as uid 185; `make -C dataplatform reports-dir` (run by the targets that write reports) creates the folder and gives that uid write access with an ACL, so it needs `setfacl` on the host (Ubuntu package `acl`).

```bash
make -C dataplatform up PROFILE=batch          # lake services + clinic-db (schema and read-only account on first start)
make -C dataplatform clinic-seed               # SYNTHETIC records, fixed seed; a re-run writes nothing
make -C dataplatform clinic-check              # seed unchanged; the Spark account can read but not write
make -C dataplatform batch                     # silver, image statistics, gold (each re-runnable: no change -> no snapshot)
make -C dataplatform gx                        # GX on silver: exit 0 = pass, 1 = failed expectation, 2 = error
make -C dataplatform gx-fail                   # corrupted copy in lake.gx_faults: expects exit 1, then drops it
make -C dataplatform down PROFILE=batch
```

`batch` is `silver`, `image-stats` and `gold` in that order; each can run alone. On the sample (laptop, 2 local cores; image statistics 4): silver about 30 s, image statistics 1 min 43 s on the first run (10,013 images, 8.9 ms per image) and nothing to compute afterwards, gold about 22 s, `gx` about 22 s, `gx-fail` about 48 s.

| Target | What it does |
|---|---|
| `silver` | bronze -> `silver.isic_images` (cleaning, diagnosis map from [reference/diagnosis_map.csv](reference/diagnosis_map.csv), dedup by sha256), `silver.isic_image_duplicates`, `silver.clinic_observations` (JDBC, read-only account), `silver.image_clinical` (left join); reconciles the counts and stops on a mismatch; prints the dedup statistics |
| `image-stats` | `silver.image_stats` from the images in MinIO (sha256 checked; size, colour, luminance, saturation, sharpness, dark border, dHash); only new images are computed |
| `gold` | `gold.image_features`, `gold.lesion_features`, `gold.patient_features`, `gold.image_labels`: insert-only, one row per entity and feature state |
| `gx`, `gx-fail`, `gx-results`, `gx-docs` | GX checkpoints, one per silver table, in one command (`quality/run_checkpoint.py`): it exits 0 only when all four pass, 1 when any expectation of any table fails (after all four ran), 2 when a checkpoint cannot run; this is the gate for the orchestration stage; summary of the last two runs into [docs/gx-results.md](docs/gx-results.md); Data Docs served on <http://127.0.0.1:18212/index.html> |
| `catalyst` | join plans and timings with and without a broadcast join -> [docs/catalyst-joins.md](docs/catalyst-joins.md) |
| `bronze-change-test` | the bronze ingest's changed-row path in the throw-away namespace `lake.bronze_test`, and that the "bronze rows differ from the manifest" check is per `dataset_id`: ingesting a second dataset exits 0 and leaves the first dataset's rows untouched (21 checks) |
| `query Q=04_gold_image_features` (`05`..`07`) | one saved query per gold table; `trino-check C=convention_check`, `C=silver_gold_snapshots` |

### Tables

| Table | Rows (sample) | Key | Notes |
|---|---:|---|---|
| `silver.isic_images` | 10,013 | `dataset_id`, `isic_id` | 10,015 bronze images minus 2 exact duplicates; original diagnosis text kept next to `diagnosis_ham7` and `diagnosis_milk11` |
| `silver.isic_image_duplicates` | 2 | `dataset_id`, `isic_id` | `ISIC_0029861` = `ISIC_0024366`, `ISIC_0029938` = `ISIC_0024777` (same lesion, same labels) |
| `silver.clinic_observations` | 9,812 | `observation_id` | SYNTHETIC; partitioned by `years(observed_at)` |
| `silver.image_clinical` | 10,013 | `dataset_id`, `isic_id` | 9,810 with an observation, 203 without (left join) |
| `silver.image_stats` | 10,013 | `dataset_id`, `isic_id` | `stats_version` 1 |
| `gold.image_features` | 10,013 | `isic_id` + `event_timestamp` | |
| `gold.lesion_features` | 7,470 | `lesion_id` + `event_timestamp` | |
| `gold.patient_features` | 4,952 | `patient_id` + `event_timestamp` | patients with at least one observation (34 of 4,986 have none) |
| `gold.image_labels` | 10,013 | `isic_id` + `event_timestamp` | labels for training sets, kept out of the feature tables |

Every silver and gold row has `event_timestamp`, `ingested_at`, `ingest_run_id` and `record_hash`. Lineage is table-level: each write stores its source tables and their snapshot ids as Iceberg snapshot summary properties (`source-tables`, `job`, `ingest-run-id`); see `trino-check C=silver_gold_snapshots` and the `$snapshots` tables.

Memory (`docker stats`, sampled about every 4 s): peak 2.9 GiB in total during the image statistics (Spark 1.6 GiB, Trino 1.1 GiB, MinIO 0.3 GiB), 2.4 GiB during `gx` and 2.5 GiB during `gx-fail` (Spark 1.2 GiB), 3.9 GiB during `catalyst` (Spark 2.6 GiB with its 2 GB driver), the peak of the stage.

### Screenshot commands

Use a clean shell prompt for terminal screenshots (no user, host or folder name in it), e.g. `PS1='$ '` in bash or `PROMPT='$ '` in zsh, and run the commands from the repository root. With the batch profile up and `batch`, `gx` and `gx-fail` done:

| Screenshot | Command |
|---|---|
| GX passing report | `make -C dataplatform gx-docs`, open <http://127.0.0.1:18212/index.html>, then the newest `silver-...` run of `silver_isic_images` (all expectations green); the terminal of `make -C dataplatform gx` shows the summary and `"success": true` |
| GX failing report | same page, the newest `gx_faults-...` run of `silver_isic_images` (6 failed expectations with unexpected values); the terminal of `make -C dataplatform gx-fail` shows the `FAILED` lines and `the checkpoint failed as expected (exit 1)` |
| Gold query in Trino | `make -C dataplatform query Q=04_gold_image_features` (also `05_gold_lesion_features`, `06_gold_patient_features`, `07_gold_image_labels`) |

The Data Docs are served from `DP_REPORTS_DIR` on `127.0.0.1`, so the browser shows no file path. Stop the server with Ctrl-C.

### Evidence (stage S2)

These numbers and the screenshots describe the seeded clinic state (`make -C dataplatform clinic-reseed` restores it). The stream writer adds rows to clinic-db; the orchestration section below shows the counts on that live state.

| Item | Evidence |
|---|---|
| Bronze -> silver, cleaning and dedup | `spark/jobs/silver.py`; the run log prints `dup_sha256_groups 2`, `dup_sha256_rows_dropped 2`, `silver_images 10013`; `silver.isic_image_duplicates` |
| JDBC source joined into silver | `clinic-db/initdb/`, `clinic/seed.py`; reconciliation in the run log: 10,013 images = 9,810 matched + 203 without observation; 9,812 clinic rows = 9,810 matched + 2 on dropped duplicates + 0 orphans |
| Gold feature tables | `spark/jobs/gold.py`; `trino/queries/04..07`; `trino-check C=convention_check` |
| Catalyst and broadcast join | [docs/catalyst-joins.md](docs/catalyst-joins.md) |
| Data quality (GX) | `quality/`; [docs/gx-results.md](docs/gx-results.md); exit codes: clean silver 0, corrupted copy 1 |
| Idempotency | re-running `batch` writes nothing: same snapshot ids for all nine silver and gold tables (`trino-check C=silver_gold_snapshots`) |
| Tests | `make -C dataplatform test` (host), `make -C dataplatform test-image` (Spark test image: the job image plus pytest, Spark tests included), `make -C dataplatform bronze-change-test` |

Screenshots (taken 2026-12-17 on the sample; commands in "Screenshot commands" above):

| What | Screenshot |
|---|---|
| GX Data Docs, all validation runs: the clean run passes on all four tables, the fault run fails on `isic_images` | [batch-gx-overview.png](docs/images/batch-gx-overview.png) |
| GX passing report: `silver_isic_images` on clean silver, 21 of 21 expectations | [batch-gx-pass.png](docs/images/batch-gx-pass.png) |
| GX failing report: `silver_isic_images` on `lake.gx_faults`, 6 of 21 failed, with unexpected values | [batch-gx-fail.png](docs/images/batch-gx-fail.png) |
| `make gx-fail` in the terminal: failed expectations and the expected exit 1 | [batch-gx-fail-terminal.png](docs/images/batch-gx-fail-terminal.png) |
| Gold query in Trino (`04_gold_image_features`) | [batch-gold-query.png](docs/images/batch-gold-query.png) |

## Stream: CDC + Kafka + Flink

clinic-db changes become an append-only event stream. Debezium reads them through logical replication and flattens them (`ExtractNewRecordState`). The events go to Kafka as Avro, with the schemas in Apicurio Registry (rule BACKWARD). Two PyFlink jobs window them by event time: a Table API job keyed by lesion and a DataStream API job keyed by patient, with a late side output. Their outputs follow the lake convention (`window_start`, `window_end`, `event_timestamp`, `ingested_at`, `ingest_run_id`, `record_hash`) and feed the feature store stage. Design, decisions and measurements: [docs/stream-design.md](docs/stream-design.md).

**The events are SYNTHETIC.** A fixed-seed writer ([clinic/writer.py](clinic/writer.py)) adds visits, re-examinations of existing lesions, first examinations of real sample images that had no observation, cancellations and deliberately late visits. CDC starts at the current WAL position (no snapshot of the seeded rows, which reach the lake through batch).

### Run it

Prerequisites: the batch stage has run (`clinic-seed`), and `dataplatform/.env` also has `CLINIC_CDC_USER` and `CLINIC_CDC_PASSWORD` (the Debezium role; see `.env.example`). clinic-db uses `wal_level=logical` in every profile. Trino, Spark and MinIO stay off.

```bash
make -C dataplatform flink-image                    # once: Flink 2.3.1 + PyFlink image (about 2 min)
make -C dataplatform up PROFILE=stream              # Kafka, registry (+ BACKWARD rule), Connect, clinic-db, Flink
make -C dataplatform cdc-setup                      # publication, CDC role, grants, REPLICA IDENTITY FULL (idempotent)
make -C dataplatform cdc-register                   # create/update the Debezium connector; cdc-status shows RUNNING
make -C dataplatform writer RATE=1                  # continuous writer in the background (SEED=2026 by default)
make -C dataplatform flink-submit-table WINDOW=1m       # Table API job -> stream.lesion-activity
make -C dataplatform flink-submit-datastream WINDOW=1m  # DataStream job -> stream.patient-visits, stream.late-events
make -C dataplatform flink-jobs                     # both RUNNING; Flink UI: http://127.0.0.1:18314
make -C dataplatform kafka-tail TOPIC=stream.lesion-activity N=3   # decoded window output
make -C dataplatform kafka-lag                      # consumer lag of the Flink groups
make -C dataplatform writer-stop                    # stop the writer
make -C dataplatform flink-stop JOB=<job id>        # stop a job with a savepoint (resume: flink-submit-... SAVEPOINT=<path>)
make -C dataplatform down PROFILE=stream
```

Windows default to 5 min with a 1 min watermark delay (`WINDOW=5m WATERMARK=1m`); `WINDOW=1m` is the demo setting, which gives the first windows about 2 min after the events. Without a savepoint, a job resubmitted under the same consumer group continues from the group's committed offsets.

The writer changes clinic-db for good: after a stream run, batch counts differ from the batch-stage evidence. `make -C dataplatform clinic-reseed` truncates the clinic tables and reloads the seed. Run it with the connector removed (`cdc-reset`) or the stream stack down, otherwise the reload becomes a burst of change events.

| Target | What it does |
|---|---|
| `wal-check` | `wal_level`, slot settings, published tables with their replica identity, slots with retained WAL, the CDC role's attributes and grants |
| `cdc-status`, `cdc-config`, `cdc-reset` | connector and task state / the config (shows only `${env:...}` placeholders, never the password) / stop and remove the connector, its offsets and the slot |
| `writer-run STEPS=60` | the writer in the foreground for a fixed number of visits, then its summary (steps/s, totals, plan hash) |
| `kafka-topics` | topics with partitions, retention and cleanup policy |
| `kafka-tail TOPIC= N= OP=` | the last N records of a topic, decoded through the registry (partition, offset, schema id, key, value); `OP=c`, `u` or `d` keeps only CDC events of that kind |
| `registry-subjects`, `registry-reject-demo`, `registry-restart-check` | subjects, versions and the rule / an incompatible schema is refused with HTTP 409 / restart the registry and decode old records again |
| `flink-metrics` | running jobs: records in and out per vertex, late records dropped by the Table API job's window |
| `stream-replay-test` | the out-of-order replay through both jobs (bounded, on the session cluster), compared with the reference model; exit 0 = pass |
| `test-flink` | PyFlink unit tests in the Flink test image (no services needed) |
| `stream-stats DURATION=120` | `docker stats` sample: peak memory per service and in total |

### Topics

| Topic | Partitions | Key | Content |
|---|---:|---|---|
| `cdc.clinic.visits`, `cdc.clinic.lesion_observations` | 3 | primary key | flattened change events: the row plus `__op` (c/u/d), `__source_ts_ms`, `__source_lsn`, `__deleted` |
| `stream.lesion-activity` | 3 | `lesion_id` | examinations per lesion and window (`n_examinations`, `n_first_examinations`, `n_reexaminations`, `max_diameter_mm`, `any_bleeding`) |
| `stream.patient-visits` | 3 | `patient_id` | visits per patient and window (`n_visits`, `n_cancelled`, `minutes_first_to_last`) |
| `stream.late-events` | 1 | none | visits that arrived after their window had fired (DataStream side output) |

All data topics are kept for 7 days or 512 MB per partition. The registry's own topics (`kafkasql-*`) are kept forever, because they are its storage. Consumer groups, lag and the other internal topics: [docs/stream-design.md](docs/stream-design.md) §5.

### Replay test

```bash
make -C dataplatform stream-replay-test     # stack up; about 50 s; prints MATCH per output and REPLAY TEST PASSED
```

It writes a fixed list of out-of-order events ([flink/tests/replay_events.json](flink/tests/replay_events.json)) to 1-partition test topics. Then it runs both jobs bounded and compares every output window, and the late set, with the pure-Python reference model ([flink/jobs/window_model.py](flink/jobs/window_model.py)).

**Lateness, live versus replay.** Both use the same rule: an event is late when its window has already closed under the watermark. The replay is exact, so its late set matches the model one to one. Live runs flag fewer events as late, for two reasons. The source watermark is the minimum over the 3 partitions. The DataStream job's Python window function also sees a new watermark only when a bundle of records is flushed. Live, an event that is clearly late (the writer's 10-minute-late visits) always reaches `stream.late-events` or `numLateRecordsDropped`, while one that is only seconds behind may still be counted in its window. Details: [docs/stream-design.md](docs/stream-design.md) §7.

### Screenshot commands

Use a clean shell prompt (no user, host or folder name in it), e.g. `PS1='$ '` in bash or `PROMPT='$ '` in zsh, and run the commands from the repository root. Before the screenshots, the stream profile must be up, the connector RUNNING, the writer running (`writer RATE=1`), and both jobs submitted with `WINDOW=1m` for at least 3 minutes.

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

### Evidence (stage S3)

| Item | Evidence |
|---|---|
| Logical replication, least-privilege role | `clinic-db/initdb/03-cdc.sh`; `make wal-check` (`wal_level logical`; role with `LOGIN REPLICATION`, no superuser; `SELECT` on the four tables only) |
| Batch unchanged after `wal_level=logical` | `clinic-check`: same counts and md5 values as S2; `silver`: 10,013 / 9,810 / 9,812 as S2 |
| CDC events | inserts, updates and deletes decoded from the CDC topics; deletes needed `REPLICA IDENTITY FULL` (with DEFAULT, their non-key columns were placeholders) |
| Registry | 409 on an incompatible schema; old records still decode after a registry restart (KafkaSQL storage) |
| Lag | with the writer at 1 visit/s: lag 0-5; 17-26 per partition after a 60 s savepoint pause; drained within 30 s of resuming |
| Windows and late events | replay test passed (6/6 and 5/5 windows, late set `['7']`); live: both jobs RUNNING on the session cluster, late visits in `stream.late-events`, late observations counted by `numLateRecordsDropped` |
| Memory | peak 3.4-3.5 GiB in total with the writer and both jobs running (Flink TaskManager 1.2 GiB, Connect 0.9 GiB, Kafka 0.5 GiB) |
| Tests | `make -C dataplatform test` (host: writer, reference model), `make -C dataplatform test-flink` (PyFlink), `make -C dataplatform stream-replay-test` (stack up) |

Screenshots (taken 2026-12-19 on the live stream stack: writer at 1 visit/s, both jobs with `WINDOW=1m`; commands in "Screenshot commands" above):

| What | Screenshot |
|---|---|
| CDC insert: `cdc.clinic.visits` events with `__op=c`, decoded through the registry (schema id, key, row, `__source_ts_ms`, `__source_lsn`) | [stream-cdc-insert.png](docs/images/stream-cdc-insert.png) |
| CDC update: `cdc.clinic.lesion_observations` re-examinations with `__op=u` (new values and `observed_at`) | [stream-cdc-update.png](docs/images/stream-cdc-update.png) |
| CDC delete: cancelled visits with `__op=d` and `__deleted=true`, carrying the full old row (`REPLICA IDENTITY FULL`) | [stream-cdc-delete.png](docs/images/stream-cdc-delete.png) |
| Registry: rule BACKWARD (global and subject), `is_compatible: false`, **HTTP 409** on register, versions `[1]` before and after | [stream-registry-409.png](docs/images/stream-registry-409.png) |
| Consumer lag of both Flink groups per partition (`kafka-consumer-groups.sh --describe`) | [stream-kafka-lag.png](docs/images/stream-kafka-lag.png) |
| Flink UI: both jobs RUNNING on the session cluster (2 of 4 slots used) | [stream-flink-jobs.png](docs/images/stream-flink-jobs.png) |
| Flink UI: Table API job graph with the low watermark of the window operator (`GlobalWindowAggregate`) | [stream-flink-watermarks.png](docs/images/stream-flink-watermarks.png) |
| Flink UI: the window operator's Watermarks tab, per-subtask watermark and its time | [stream-flink-watermarks-subtask.png](docs/images/stream-flink-watermarks-subtask.png) |
| Window output of the Table API job: `stream.lesion-activity` with `window_start`, `window_end`, `event_timestamp`, `ingest_run_id`, `record_hash` | [stream-window-lesion.png](docs/images/stream-window-lesion.png) |
| Window output of the DataStream job: `stream.patient-visits` | [stream-window-patient.png](docs/images/stream-window-patient.png) |

## Orchestration: Airflow

Airflow 3.4.1 runs the batch path as one DAG, `lake_batch`: upload → bronze → silver → image statistics → GX gate → gold → Feast materialise → snapshot report. Each task starts one container of the Spark job image (the Feast image for the materialise task) with the same command as its make target, through a Docker API proxy that allows only the calls the operator makes. The GX gate stops the run on a failed expectation: gold is not run, and the run fails. Design, decisions and measurements: [docs/orchestration-design.md](docs/orchestration-design.md).

### Run it

```bash
make -C dataplatform airflow-secrets                 # once: fills the empty Airflow secrets in .env (prints names only)
make -C dataplatform spark-image airflow-image feast-image  # images tagged with the commit of their code
make -C dataplatform up PROFILE=orchestration        # Airflow, MinIO, catalog-db, clinic-db, the Docker API proxy
make -C dataplatform test-dags                       # DAG import and integrity tests (Airflow test image, no network)
make -C dataplatform airflow-unpause                 # the DAG is created paused; this starts the daily schedule
make -C dataplatform airflow-trigger                 # a normal run (DATASET=isic2018_task3_train by default)
make -C dataplatform airflow-fault-demo              # a run that the GX gate stops; real silver is not touched
make -C dataplatform airflow-runs                    # runs and their states
make -C dataplatform down PROFILE=orchestration
```

The UI is at <http://127.0.0.1:18410> (user `admin`, password `AIRFLOW_ADMIN_PASSWORD` from `.env`). A run waits in `queued` while the DAG is paused. Unpausing also starts the run of the last daily interval, because `catchup` is off and the schedule is `@daily`. One run is active at a time, and one Spark job at a time (pool `spark` with one slot).

The DAG reads clinic-db as it is: after the stream stage, that includes the writer's rows. `make -C dataplatform clinic-reseed` (the clinic owner account, never from Airflow) restores the seeded state.

| Target | What it does |
|---|---|
| `airflow-tasks RUN=<run id>` | task states of one run |
| `airflow-log RUN=<run id> TASK=<task> TRY=<n>` | one task's log as plain lines (default `snapshot_report`, attempt 1); logs live in the `airflow-logs` volume, under `dag_id=lake_batch/run_id=<run id>/task_id=<task>/` |
| `snapshot-report` | the current snapshot id of every silver and gold table and one digest over them (read-only; the same job as the DAG's last task) |
| `docker-api-check` | from the scheduler: the operator's calls are allowed; exec, pull, container listing and a bind mount outside the data folders get HTTP 403 |
| `airflow-pause`, `airflow-unpause` | turn the daily schedule off or on |
| `stats DURATION=240` | `docker stats` sample of the services and of the job containers (named `job-<task>`) |
| `jenkins-phase2-lint`, `-register`, `-build`, `-status` | the Jenkins job for this folder ([ci/Jenkinsfile](ci/Jenkinsfile)); needs `JENKINS_USER` and `JENKINS_API_TOKEN` in `.env` |

### Screenshot commands

Use a clean shell prompt (no user, host or folder name in it), e.g. `PS1='$ '` in bash or `PROMPT='$ '` in zsh, and run the commands from the repository root. With the orchestration profile up, one successful run and one fault-demo run done:

| Screenshot | Command |
|---|---|
| Graph of a successful run | UI → Dags → `lake_batch` → Runs → a run with state success → Graph (all tasks green; `prepare_faults` and `drop_faults` skipped) |
| Graph of the run stopped by GX | the same for the run with `gx_demo_faults` true (`gx_gate` failed after one attempt, `gold` and `snapshot_report` upstream_failed, `drop_faults` green) |
| Snapshot report of two runs | `make -C dataplatform airflow-runs`, then `make -C dataplatform airflow-log RUN=<run id> TASK=snapshot_report` for two successful runs (the same digest) |

### Evidence

| Item | Evidence |
|---|---|
| Airflow services, pinned | `airflow/Dockerfile` (slim image by digest, official constraints file with its sha256 checked by `check-lock`), `compose/compose.yaml`; all services healthy, UI answers 200, the admin login works and the default `admin:admin` gets 401 |
| DAG import test | `make test-dags`: 15 passed with `--network none` |
| Run on live clinic data | silver: 9,867 clinic observations (seed 9,812), 10,013 images = 9,865 matched + 148 without observation (seed 9,810 + 203); GX gate 43 of 43 passed; gold appended 1,573 image, 1,538 lesion and 1,118 patient feature versions |
| Run stopped by GX | `gx_gate` exit 1, failed after its first attempt (no retry): 6 of 21 `silver_isic_images` expectations failed on the fault copy; `gold` and `snapshot_report` upstream_failed; `drop_faults` dropped the copy |
| Idempotency | the next run on the same input: 0 new images, no silver snapshot, 0 gold versions; the snapshot report of both runs shows the same nine snapshot ids and digest, and so does a run after the fault demo |
| Memory | one whole run sampled every 5 s: peak 2.7 GiB in total; Spark silver 1.6 GiB, gold 1.3 GiB, GX gate 1.2 GiB; Airflow 0.9 GiB (scheduler 533 MiB, api-server 175 MiB, dag-processor 134 MiB, database 37 MiB) |
| Docker API limited | `make docker-api-check`: 5 allowed, 4 refused with HTTP 403 |
| Jenkins job `milk10k-phase2` | reads `phase2` from GitHub (`ci/phase2-job.xml`, polls every 5 minutes); build #1 passed all stages: Ruff, host tests 84 passed, locks in sync, DAG tests 15 passed; Jenkins memory peak 1,277 MiB of 2 GiB |
| Phase 1 job unchanged | the `milk10k` job config matches the repository root's `ci/jenkins/jobs.groovy`; build #34 is UNSTABLE only because its Kubernetes stage found the local minikube cluster stopped (by design); every other stage passed |

Screenshots (commands in "Screenshot commands" above):

| What | Screenshot |
|---|---|
| Graph of a successful run: all tasks green, the fault branch skipped | [orch-airflow-success.png](docs/images/orch-airflow-success.png) |
| Graph of the run stopped by GX: `gx_gate` failed, `gold` and `snapshot_report` upstream_failed, `drop_faults` green | [orch-airflow-gx-stopped.png](docs/images/orch-airflow-gx-stopped.png) |
| Snapshot report of the first successful run | [orch-snapshot-run1.png](docs/images/orch-snapshot-run1.png) |
| Snapshot report of the next run on the same input: the same nine ids and digest | [orch-snapshot-run2.png](docs/images/orch-snapshot-run2.png) |
| Jenkins: both jobs | [orch-jenkins-jobs.png](docs/images/orch-jenkins-jobs.png) |
| `milk10k-phase2` build #1, all stages green | [orch-jenkins-phase2.png](docs/images/orch-jenkins-phase2.png) |
| `milk10k` build #34: all stages green except Kubernetes (UNSTABLE: the minikube cluster was not running) | [orch-jenkins-phase1.png](docs/images/orch-jenkins-phase1.png) |

## Feature store: Feast

Feast 0.69.0 serves the gold features. The offline store is the lake: the Spark offline store reads the gold Iceberg tables in place. The online store is the Feast redis online store, served by Valkey (Redis-compatible, BSD-3). The registry is a SQL registry in its own database on `catalog-db`. Entities are `image`, `lesion` and `patient`; there are three gold feature views and one stream view, `lesion_activity`. A small consumer pushes each window of `stream.lesion-activity` to both stores; Airflow's `feast_materialize` task refreshes the online store from gold. Everything runs in one Feast image: a Java 17 runtime with the Spark install, the lake jars and the Feast packages. Design, decisions and measurements: [docs/feature-store-design.md](docs/feature-store-design.md).

### Run it

Valkey keeps no data across restarts (no AOF or RDB file). After `up PROFILE=features` or `up PROFILE=freshen` the online store is empty until `make feast-materialize` runs, so run it before any online lookup.

```bash
make -C dataplatform feast-secrets                   # once: registry account and Valkey password in .env (names only)
make -C dataplatform feast-image                     # Java 17 runtime + the Spark install + the Feast packages
make -C dataplatform up PROFILE=features             # MinIO, catalog-db, Valkey
make -C dataplatform feast-registry-setup            # registry role and database (an existing catalog-db volume)
make -C dataplatform feast-apply                     # push table if missing, feast apply, list the objects
make -C dataplatform feast-materialize               # the three gold views into Valkey
make -C dataplatform feast-online ENTITY=lesion      # three sample keys (or ID=<key>); ENTITY=image|lesion|patient
make -C dataplatform test-feast                      # point-in-time tests against the lake
make -C dataplatform down PROFILE=features
```

Freshen demo, with `WINDOW=1m` (target: a clinic change is online within 150 s; with the default 5-minute window, within about 6.5 min):

```bash
make -C dataplatform up PROFILE=freshen              # stream stage + MinIO, catalog-db, Valkey (no Trino, Spark, Airflow)
make -C dataplatform cdc-register
make -C dataplatform feast-materialize               # the online store starts empty
make -C dataplatform flink-submit-table WINDOW=1m WATERMARK=1m
make -C dataplatform writer                          # later events move the watermark
make -C dataplatform freshen-start                   # the consumer: Kafka -> push to the online and the offline store
make -C dataplatform freshen-latency RUNS=3          # marker test: commit -> online, then the offline check
make -C dataplatform freshen-restart-check           # stop 90 s, start, then compare the topic with both stores
make -C dataplatform feast-snapshots                 # snapshots of the push table; make feast-compact to tidy it
make -C dataplatform writer-stop freshen-stop
make -C dataplatform down PROFILE=freshen
```

| Target | What it does |
|---|---|
| `feast-plan`, `feast-objects` | what `feast apply` would change; the entities, data sources and feature views in the registry |
| `freshen-logs` | the consumer's last lines: windows per push, push time, `push_done - window_end` |
| `freshen-verify` | online values against the latest window per lesion in the topic (only lesions whose latest window was appended after Valkey started; older ones are counted as skipped), every topic window in the push table, retrieval against an as-of answer |
| `freshen-replay-check REPLAY=100` | moves the consumer's offsets back, starts it, then `freshen-verify` (duplicates offline, nothing changed online) |
| `feast-compact EXPIRE_MINUTES=60 KEEP_SNAPSHOTS=5` | rewrites the push table's small files and expires old snapshots; run it after each demo |
| `stats DURATION=900` | `docker stats` sample, as in the other stages |

The DAG's `feast_materialize` task needs the Feast image of the current commit: `make up PROFILE=orchestration` checks it.

### Screenshot commands

Use a clean shell prompt (no user, host or folder name in it), e.g. `PS1='$ '` in bash or `PROMPT='$ '` in zsh, and run the commands from the repository root.

| Screenshot | Command |
|---|---|
| Registered objects | profile `features` up: `make -C dataplatform feast-apply` (the end of the output: entities, data sources, feature views) |
| Online lookup | profile `features` up: `make -C dataplatform feast-materialize`, then `make -C dataplatform feast-online ENTITY=lesion` (and `ENTITY=image`, `ENTITY=patient`) |
| Latency marker test | profile `freshen` up, Flink job and writer running, consumer started: `make -C dataplatform freshen-latency RUNS=3` |
| Point-in-time tests | profile `features` up: `make -C dataplatform test-feast` (the fixture table, the push line, the lake test line, `4 passed`) |
| Airflow graph with `feast_materialize` | profile `orchestration` up, one successful run: UI → Dags → `lake_batch` → Runs → a run with state success → Graph |

### Evidence

| Item | Evidence |
|---|---|
| Apply | `feast apply` on the SQL registry: 3 entities, 5 data sources, 4 feature views; `feast plan`: no changes to infrastructure |
| Online lookups | three sample keys per view returned their gold values (nulls only where gold has nulls) |
| Airflow run | `lake_batch` with `feast_materialize` succeeded; the task materialised the three views in 9.0 s; `make test-dags`: 17 passed |
| Freshen latency | `WINDOW=1m`, two series of 3 runs: commit → online 105.4 s, 115.7 s, 125.4 s, and 88.6 s, 101.2 s, 109.1 s (target ≤ 150 s); in all 6 runs the marker window was in the offline store and historical retrieval returned it at `window_end` |
| Restart | consumer stopped 90 s, then started: lag 0; online 1,552 lesions, 0 mismatches with the topic; all 3,795 topic windows in the push table; retrieval of 200 windows, 0 mismatches |
| Replay | offsets moved back 300 records: 300 duplicate rows offline, online unchanged (0 mismatches), retrieval over 100 duplicated windows unchanged (0 mismatches) |
| Point-in-time tests | `make test-feast`: 4 passed: the fixture boundaries, tie-break and TTL; push, then retrieve in the same process; the lake test, 200 rows, 0 mismatches against an independent as-of query; no label from a feature view |
| Push table upkeep | 21 snapshots and 21 files after about 17 minutes of pushes; after `feast-compact`, 5 snapshots and 1 file, rows unchanged |
| Memory | freshen demo peak 3,927 MiB in one sample (with a check container), the demo services 3,144 MiB; Airflow run with `feast_materialize`: the task's container 868 MiB, the largest total 3,472 MiB (during silver) |

| What | Screenshot |
|---|---|
| `feast apply`: entities, data sources and feature views in the registry | [fs-feast-apply.png](docs/images/fs-feast-apply.png) |
| Online lookup of three lesions right after `feast-materialize` | [fs-online-lookup.png](docs/images/fs-online-lookup.png) |
| Latency marker test: 88.6, 101.2, 109.1 s, offline checks 3/3 | [fs-freshen-latency.png](docs/images/fs-freshen-latency.png) |
| Point-in-time tests: fixture cases, push line, lake test with 0 mismatches, 4 passed | [fs-pit-test.png](docs/images/fs-pit-test.png) |
| Airflow graph: `feast_materialize` green between `gold` and `snapshot_report` | [fs-airflow-materialize.png](docs/images/fs-airflow-materialize.png) |

## Extensions: drift view, training-set lineage, image scan

Three additions that connect the platform to the main project's model service. The **drift view** takes the API's prediction events (flag `PREDICTION_EVENTS`, off by default) through Kafka and a Flink job to a Grafana dashboard: the predicted class distribution per window and its PSI against the model's out-of-fold predictions. **Training-set lineage** builds a training set from gold labels and Feast features, and logs its Iceberg snapshots, the feature view and a content hash to a new MLflow experiment in the main project's store. The **image scan** runs Trivy on the platform's images and the pinned MinIO image, by hand and as a Jenkins stage. Design: [docs/extensions-design.md](docs/extensions-design.md).

### Run it

```bash
# Image scan (no stack needed)
make -C dataplatform scan-images                     # report only; SCAN_FAIL_ON=critical to enforce

# Training-set lineage (profile features, gold built; `make mlflow-import` at the repository root first)
make -C dataplatform up PROFILE=features
make -C dataplatform training-set                    # twice: the second run logs the same hash
make -C dataplatform training-set-verify
make -C dataplatform down PROFILE=features

# Drift view (nothing else running; about 4.1 GiB)
make -C dataplatform api-events-image
make -C dataplatform drift-api drift-up drift-submit
MILK10K_DATA_DIR=<prepared dataset> make -C dataplatform drift-load   # 10 min MILK10k, then 10 min HAM10000
make -C dataplatform drift-down
```

Details: [docs/drift-view.md](docs/drift-view.md), [docs/training-set-lineage.md](docs/training-set-lineage.md), [docs/image-scan.md](docs/image-scan.md).

### Screenshot commands

Use a clean shell prompt (no user, host or folder name in it), e.g. `PS1='$ '` in bash or `PROMPT='$ '` in zsh, and run the commands from the repository root.

| Screenshot | Command |
|---|---|
| Trivy summary | `make -C dataplatform scan-images` (the summary table and the report-only line at the end); the saved table alone: `cat dataplatform/reports/trivy/summary.txt` |
| MLflow lineage run | `make mlflow-ui`, then the experiment `milk10k-training-set-lineage` → the latest run: the tags `iceberg.*.snapshot_id` and `content_sha256`, the parameters, and the dataset `milk10k-training-set` |
| Drift dashboard, both phases | during or right after `drift-load` (Grafana keeps the series): Grafana → Dashboards → MILK10k: prediction drift, time range covering both phases (last 30 minutes) |

### Evidence

| Item | Evidence |
|---|---|
| Image scan | Trivy 0.77.0 by digest, signature checked once. Baseline: CRITICAL 4 / 2 / 4 / 6 / 0 and HIGH 104 / 11 / 101 / 249 / 0 for Spark, Flink, Feast, Airflow and MinIO; 7 fixable CRITICAL findings would block under `SCAN_FAIL_ON=critical`. Screenshot: [ext-trivy-summary.png](docs/images/ext-trivy-summary.png). Largest Trivy container 322 MiB (limit 1 GiB). The Jenkins run is still to come |
| Lineage | 10,013 rows, 29 columns; content hash `15298ddd65e8…` in three runs at the same snapshots; changed-input test: a different hash after one new feature version; the main project's 2 experiments and 52 runs unchanged (fingerprint before and after) Screenshots: [ext-mlflow-lineage.png](docs/images/ext-mlflow-lineage.png), [ext-mlflow-lineage-params.png](docs/images/ext-mlflow-lineage-params.png). |
| Drift, flag off | in-process comparison before and after the change: `/predict` bodies, status codes, header names and the 27 `/metrics` series identical; `make test-all` with the 479-lesion parity test passed |
| Drift, flag on | 1,202 requests, 0 events dropped. PSI per 5-minute window: 0.18-0.30 with MILK10k test lesions, 2.19-2.27 with HAM10000 images. The MILK10k level matches the stored test predictions (0.239) Screenshot: [ext-drift-dashboard.png](docs/images/ext-drift-dashboard.png). |
| Memory | drift demo: all containers 4,094 MiB in the largest sample (API 2,099 MiB); swap +147 MiB. Lineage build: 1,373 MiB |

Screenshots (commands in "Screenshot commands" above):

| What | Screenshot |
|---|---|
| Trivy summary of the five images (the saved table; this run reused the cached database, so 0-2 s per image) | [ext-trivy-summary.png](docs/images/ext-trivy-summary.png) |
| MLflow lineage run: snapshot ids, content hash, dataset `milk10k-training-set` | [ext-mlflow-lineage.png](docs/images/ext-mlflow-lineage.png) |
| MLflow lineage run: the `image_features` view parameters | [ext-mlflow-lineage-params.png](docs/images/ext-mlflow-lineage-params.png) |
| Drift dashboard over both phases: class shares, PSI crossing the 0.5 line at the switch to HAM10000. The short 0 before the first window came from the first exporter version, since fixed | [ext-drift-dashboard.png](docs/images/ext-drift-dashboard.png) |

## Data

The data are ISIC Archive images. They are never stored in this repository: the script writes them to a folder outside it, set by `DP_DATA_DIR` in `dataplatform/.env`.

Local sample: the ISIC 2018 Task 3 training package (10,015 dermoscopic images, about 2.8 GB; <https://challenge.isic-archive.com/data/>). Licence per image is CC-BY-NC: non-commercial use only, with the attribution in [docs/isic2018-citation.md](docs/isic2018-citation.md).

```bash
# per-image licence and attribution come from the ISIC Archive API through its official CLI,
# installed as an isolated tool (needs Python 3.12 or newer; the extra pin is needed because
# the CLI does not pin one of its dependencies and the newest release breaks it)
uv tool install isic-cli==12.8.0 --with retryable-requests==0.1.2

python3 dataplatform/ingest/fetch_isic_sample.py
```

The script is resumable and idempotent: it resumes an interrupted download, skips files whose sha256 already matches, and rewrites the manifest. It writes, under `$DP_DATA_DIR/isic2018_task3_train/`: the zip, `images/`, `manifest.csv` (object_key, bytes, sha256, source_dataset, source_package_url, licence, licence_level, attribution, isic_id, patient_id, lesion_id) and `manifest.meta.json` (package URL and sha256, metadata source). Tests: `make -C dataplatform test` (host, uv environment `dataplatform/.venv`) and `make -C dataplatform test-image` (inside the Spark job image, Spark tests included).

## Data licence and attribution

- The ISIC 2018 images are licensed CC-BY-NC: **non-commercial use only**.
- The images are never redistributed and never committed to this repository.
- Source: the ISIC Archive and the ISIC 2018 challenge (<https://challenge.isic-archive.com/data/>). Wherever the data are shown or described, cite them as the challenge page requires: HAM10000 Dataset: (c) ViDIR Group, Department of Dermatology, Medical University of Vienna; MSK Dataset: (c) Anonymous. Full text and references: [docs/isic2018-citation.md](docs/isic2018-citation.md).

## Configuration

Copy `dataplatform/.env.example` to `dataplatform/.env` and set the values. The example lists variable names only. `dataplatform/.env` is ignored by git; never commit it.
