# Lake: MinIO, Iceberg and Trino

The raw images sit in MinIO. Spark writes two bronze Iceberg tables from the package manifest and the ISIC metadata, and Trino queries them. Spark and Trino share one Iceberg JDBC catalog (`lake`) on PostgreSQL. Design and decisions: [lake-design.md](lake-design.md).

## Run it

Needs `make -C dataplatform env` and `make -C dataplatform fetch-sample` once ([quick start](../README.md#quick-start)).

```bash
make -C dataplatform demo-lake    # start MinIO, the catalog database and Trino, upload the sample, write bronze, one query
make -C dataplatform stop-lake    # stop and remove the containers (volumes are kept)
```

`demo-lake` runs `spark-image` (only when the job image of the current commit is missing), `up PROFILE=lake` (waits until every service is healthy), `ingest` (`upload`, then `bronze`) and `query Q=01_images_per_dataset`. Time and memory from a fresh clone are in [the docs index](README.md#fresh-clone-run).

On an earlier run, `ingest` took about 1 minute on the sample (upload 44 s, bronze 17 s). A second `ingest` uploads 0 objects, writes 0 rows and creates no new snapshot.

| Service | Host port | Notes |
|---|---|---|
| MinIO S3 API / console | 18110 / 18111 | Chainguard image pinned by digest, runs as UID 65532; buckets `raw` (images, package files) and `lakehouse` (Iceberg warehouse) |
| `minio-init` (one-shot) | none | creates the buckets, the policy `lake-readwrite` and the user `lake`; Trino, Spark and the upload use only `lake`, the root account only this step |
| Iceberg catalog database (PostgreSQL 18.7) | 18112 | JDBC catalog tables, schema V1 |
| Trino 484 | 18113 | catalog `lake`, heap capped at 1.5 GB |
| Spark 4.1.4 job image (on demand) | none | Iceberg 1.12.0; never started by `up` (profile `lake-jobs`) |

Memory on the sample (`docker stats --no-stream`): about 0.9 GiB idle (Trino 761 MiB, MinIO 125 MiB, catalog 19 MiB); peak 2.5 GiB during the bronze job (Spark 1.1 GiB, Trino 0.9 GiB, MinIO 0.4 GiB).

## Sample download

`make -C dataplatform fetch-sample` installs the ISIC Archive's official CLI, `isic-cli` 12.8.0, as an isolated uv tool, with `retryable-requests` 0.1.2 pinned, because the CLI does not pin it and the newest release breaks it. Per-image licence and attribution come from the ISIC Archive API through that CLI.

The download resumes when interrupted, skips files whose sha256 already matches, and rewrites the manifest. Under `$DP_DATA_DIR/isic2018_task3_train/` it writes the zip, `images/`, `manifest.csv` (object_key, bytes, sha256, source_dataset, source_package_url, licence, licence_level, attribution, isic_id, patient_id, lesion_id) and `manifest.meta.json` (package URL and sha256, metadata source).

## Tables

| Table | Rows (sample) | Partitioned by | Source |
|---|---:|---|---|
| `lake.bronze.isic_image_objects` | 10,015 | `dataset_id` | `manifest.csv`: object key, URI `s3://raw/...`, bytes, sha256, licence, attribution |
| `lake.bronze.isic_metadata` | 10,015 | `dataset_id`, `diagnosis_1` | ISIC metadata CSV: age, sex, site, diagnosis levels, ... |

Every bronze row carries the entity keys `isic_id`, `lesion_id`, `patient_id` (NULL on the sample) and `event_timestamp` (UTC): the release instant of its dataset, read from [ingest/dataset_releases.csv](../ingest/dataset_releases.csv) (sample: 2018-08-14, the HAM10000 data descriptor). Lineage: `ingested_at`, `ingest_run_id`, `source_file`, `source_file_sha256`, `source_package_sha256`, `record_hash`. The convention is in [lake-design.md](lake-design.md) section 5.


## Other targets

With the lake stack up:

```bash
make -C dataplatform queries                               # the three saved bronze queries (trino/queries/01-03)
make -C dataplatform query Q=02_diagnosis_distribution     # one saved query
make -C dataplatform lake-ls                               # buckets, sizes, objects, bronze files (mc, as user lake)
make -C dataplatform catalog-check                         # Spark and Trino create and read each other's table
make -C dataplatform upload                                # only the upload step of ingest
make -C dataplatform bronze                                # only the bronze step of ingest
make -C dataplatform trino-check C=bronze_snapshots        # a helper query from trino/checks/ (also bronze_ddl, bronze_partitions)
```

`lake.smoke` (tables `created_by_spark`, `created_by_trino`) is test-only: `catalog-check` writes it, and no saved query or later stage reads it.

## Evidence

| Item | Evidence |
|---|---|
| MinIO | `compose/compose.yaml` (services `minio`, `minio-init`), `minio/init.sh`, `minio/lake-policy.json`; `make -C dataplatform lake-ls` |
| Trino | `trino/etc/catalog/lake.properties`, saved queries in `trino/queries/`; `make -C dataplatform queries` |
| Table format (Iceberg) | bronze DDL in `spark/jobs/bronze_isic.py`; snapshot list; partition pruning in [partition-pruning.md](partition-pruning.md) (1 of 3 files read for `diagnosis_1 = 'Malignant'`) |
| Shared catalog | `make -C dataplatform catalog-check`; catalog DDL `catalog-db/initdb/01-iceberg-jdbc-catalog-v1.sql` |
| Idempotent ingest | second `make -C dataplatform ingest`: `uploaded 0`, `merge skipped`, same snapshot ids |

## Screenshots

The terminal shots come from `lake-ls`, `query Q=01..03` and `trino-check C=bronze_ddl` / `C=bronze_snapshots`. The console is at <http://127.0.0.1:18111> (user `lake`, its secret from `.env`).

| What it shows | File |
|---|---|
| Bucket listing with `mc` (as user `lake`) | [lake-minio-buckets.png](images/lake-minio-buckets.png) |
| MinIO console after login: buckets and images in `raw` | [lake-minio-console.png](images/lake-minio-console.png) |
| MinIO console: Iceberg table folders (`data/`, `metadata/`) | [lake-minio-console-warehouse.png](images/lake-minio-console-warehouse.png) |
| MinIO console: both bronze tables | [lake-minio-console-bronze.png](images/lake-minio-console-bronze.png) |
| Saved query, images per dataset | [lake-trino-query-dataset.png](images/lake-trino-query-dataset.png) |
| Saved query, diagnosis distribution | [lake-trino-query-diagnosis.png](images/lake-trino-query-diagnosis.png) |
| Saved query, licence summary | [lake-trino-query-licence.png](images/lake-trino-query-licence.png) |
| Bronze table DDL (`SHOW CREATE TABLE`) | [lake-bronze-ddl.png](images/lake-bronze-ddl.png) |
| Bronze snapshot list | [lake-bronze-snapshots.png](images/lake-bronze-snapshots.png) |

