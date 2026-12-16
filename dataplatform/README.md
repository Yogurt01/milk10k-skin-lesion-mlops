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
| `features` | feature store and its online store |

From the repository root:

```bash
make -C dataplatform help                  # list the targets
make -C dataplatform config                # validate the Compose file (starts nothing, prints no secrets)
make -C dataplatform up PROFILE=lake       # start the services of one profile
make -C dataplatform status                # show the project's containers
make -C dataplatform down PROFILE=lake     # stop and remove them (volumes are kept)
```

All targets use the Compose project name `milk10k-data`, so they never touch the phase 1 stack (`milk10k`). `PROFILE` must be one of the names above. Settings come from `dataplatform/.env`, created from `dataplatform/.env.example`; host ports are in [docs/ports.md](docs/ports.md).

Profile `lake` has its services (MinIO, the Iceberg catalog database, Trino; Spark jobs run on demand); the other profiles get theirs with their stage, and `up` starts nothing for them yet. Design: [docs/lake-design.md](docs/lake-design.md); versions: [docs/versions.md](docs/versions.md).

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

The script is resumable and idempotent: it resumes an interrupted download, skips files whose sha256 already matches, and rewrites the manifest. It writes, under `$DP_DATA_DIR/isic2018_task3_train/`: the zip, `images/`, `manifest.csv` (object_key, bytes, sha256, source_dataset, source_package_url, licence, licence_level, attribution, isic_id, patient_id, lesion_id) and `manifest.meta.json` (package URL and sha256, metadata source). Unit tests: `serving/.venv/bin/python -m pytest dataplatform/tests`.

## Data licence and attribution

- The ISIC 2018 images are licensed CC-BY-NC: **non-commercial use only**.
- The images are never redistributed and never committed to this repository.
- Source: the ISIC Archive and the ISIC 2018 challenge (<https://challenge.isic-archive.com/data/>). Wherever the data are shown or described, cite them as the challenge page requires: HAM10000 Dataset: (c) ViDIR Group, Department of Dermatology, Medical University of Vienna; MSK Dataset: (c) Anonymous. Full text and references: [docs/isic2018-citation.md](docs/isic2018-citation.md).

## Configuration

Copy `dataplatform/.env.example` to `dataplatform/.env` and set the values. The example lists variable names only. `dataplatform/.env` is ignored by git; never commit it.
