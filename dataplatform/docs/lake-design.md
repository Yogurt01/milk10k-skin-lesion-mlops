# Lake design: MinIO + Iceberg + Trino

Status: **approved by the owner with changes** (2026-12-16; the decisions are listed in section 0). Built step by step on branch `data-lake`. Versions and digests are in [versions.md](versions.md); host ports follow [ports.md](ports.md).

Goal of the stage: a queryable lakehouse on the local sample (ISIC 2018 Task 3 training, 10,015 images): raw image objects in MinIO, bronze Iceberg tables for the image objects and the ISIC metadata, written by Spark, read by Trino, sharing one Iceberg JDBC catalog on PostgreSQL (D3).

## 0. Owner decisions on the proposal (2026-12-16)

1. `event_timestamp`: option A (dataset release time, UTC), read from the committed reference file `dataplatform/ingest/dataset_releases.csv`; no date in code (section 5).
2. `bronze.isic_image_objects` is partitioned by `dataset_id` only; `bronze.isic_metadata` by `dataset_id` + `diagnosis_1`; the pruning evidence comes from `isic_metadata` (section 4).
3. PostgreSQL 18.7 as pinned.
4. Fallback order: JDBC catalog → Iceberg REST catalog (time-boxed, 2 h active) → Delta Lake + Hive Metastore (section 11).
5. MinIO: `minio-init` creates a non-root user `lake` whose policy allows read/write on the buckets `raw` and `lakehouse` only; Trino and Spark use only that user; the root credentials are used only by `minio-init`. `minio-init` runs on the MinIO server image (same digest), which has `bash` and `mc` (section 1).
6. The course-notes update is outside this stage.

```mermaid
flowchart LR
  SRC[("DP_DATA_DIR<br/>images, manifest.csv,<br/>metadata CSV (read-only)")]
  subgraph lake["Compose profile: lake"]
    MINIO[("MinIO<br/>buckets raw, lakehouse")]
    INIT["minio-init<br/>(one-shot mc)"]
    CAT[("catalog-db<br/>PostgreSQL, JDBC catalog")]
    TRINO["Trino<br/>catalog lake"]
  end
  subgraph jobs["run on demand (make targets)"]
    UP["upload_images.py<br/>(boto3)"]
    SPARK["Spark job<br/>bronze MERGE"]
  end
  INIT --> MINIO
  SRC --> UP --> MINIO
  SRC --> SPARK
  SPARK -- "table metadata" --> CAT
  SPARK -- "Parquet + metadata files" --> MINIO
  TRINO --> CAT
  TRINO --> MINIO
```

## 1. Services

| Service | Image | Runs | Host port (default, `.env` variable) | Volume | User |
|---|---|---|---|---|---|
| `minio` | Chainguard `minio` by digest | `server /data --console-address :9001` | 18110 → 9000 S3 API (`MINIO_API_PORT`), 18111 → 9001 console (`MINIO_CONSOLE_PORT`) | named `minio-data` → `/data` | 65532 (image default, also set explicitly) |
| `minio-init` | Chainguard `minio` by digest (same as `minio`; it contains `bash` and `mc`) | one-shot script `dataplatform/minio/init.sh`: buckets `raw` and `lakehouse`, policy `lake-readwrite` (`dataplatform/minio/lake-policy.json`), user `lake` with that policy; re-runnable, exits 0 | none | none | 65532 |
| `catalog-db` | `postgres` 18.7-alpine by digest | PostgreSQL, database `iceberg_catalog`; init script creates the catalog tables (schema V1) | 18112 → 5432 (`CATALOG_DB_PORT`) | named `catalog-db-data` | `postgres` (official entrypoint drops root) |
| `trino` | `trinodb/trino` 484 by digest | single node (coordinator also schedules work) | 18113 → 8080 (`TRINO_PORT`) | config bind-mounted read-only from `dataplatform/trino/etc/` (catalog files in `etc/catalog/`) | `trino` |
| `spark` | built from `dataplatform/spark/Dockerfile` (official Spark 4.1.4 by digest + 3 jars with pinned checksums + `boto3` pinned) | one-shot jobs only, `docker compose run --rm` from make targets | none (Spark UI not published) | `DP_DATA_DIR` read-only at `/source`; `dataplatform/ingest` and `dataplatform/spark/jobs` read-only | `spark` |

- All host ports bind to `127.0.0.1`, as in phase 1.
- `spark` carries profile `lake-jobs`, not `lake`, so `make up PROFILE=lake` never starts it; the make targets name it explicitly (`docker compose run` enables a named service's profile). The upload script runs in the same image, so no Python setup is needed on the host.
- Start order: `minio` healthy → `minio-init` completed successfully; `catalog-db` healthy; `trino` starts after `catalog-db` is healthy and `minio-init` has completed.
- Health checks: MinIO: the server image has `bash`, so the check is a `bash` `/dev/tcp` GET of `/minio/health/live` (no credentials, no extra binary). PostgreSQL: `pg_isready`. Trino: the image's `/usr/lib/trino/bin/health-check` script (to confirm in the build step).
- **MinIO non-root volume:** the image ships `/data` with mode `0777` and `/data/.minio.sys` owned by `65532:65532` (checked with `docker export`). Docker copies the mount point's ownership, mode and content into an empty named volume on first use, so `minio-data` at `/data` is writable by UID 65532 without a root chown container. Proof in the build step: `docker inspect` (user, digest) and a write test (`mc mb`, upload). Fallback if it fails: a one-shot chown with the same pinned image run as root, documented.
- Credentials: `MINIO_ROOT_USER`, `MINIO_ROOT_PASSWORD` (used only by `minio-init`), `LAKE_S3_ACCESS_KEY` (= `lake`), `LAKE_S3_SECRET_KEY` (the `lake` user, used by Trino, Spark and the upload script), `CATALOG_DB_USER`, `CATALOG_DB_PASSWORD` come from `dataplatform/.env` only (`.env.example` gets the names with empty values). Trino reads them with `${ENV:...}` in its catalog file; Spark jobs read them from the environment inside the container; `mc` gets its targets as `MC_HOST_<alias>` variables built inside the init script, and the `lake` secret is passed to `mc admin user add` on standard input. No secret appears on a command line.

## 2. Buckets and object keys

| Bucket | Content | Key layout |
|---|---|---|
| `raw` | landing zone: original files, byte for byte | images: `<object_key>` from the manifest, i.e. `isic2018/task3/train/ISIC_0024306.jpg`. Sidecar files of the package: `_manifests/isic2018/task3/train/manifest.csv`, `.../manifest.meta.json`, `.../isic_metadata_collection66.csv` |
| `lakehouse` | Iceberg warehouse | `s3://lakehouse/warehouse/<namespace>/<table>/{data,metadata}/...` (namespaces `bronze` now; `silver`, `gold` in S2) |

- The manifest's `object_key` is the single source of truth for an image's key, so bronze rows point to `s3://raw/<object_key>`. Later packages (S7) get their own prefix (`<dataset>/<task>/<split>/`).
- Each image object stores its sha256 as user metadata (`x-amz-meta-sha256`) and is uploaded with an S3 SHA-256 checksum, so MinIO rejects a corrupted upload.

## 3. Catalog: one Iceberg JDBC catalog for both engines

Both engines run the **same Iceberg library (1.12.0)**: Spark through `iceberg-spark-runtime-4.1_2.13`, Trino 484 because it bundles Iceberg 1.12.0. Four settings must match, otherwise each engine sees its own, empty catalog:

| Must match | Value | Spark property (`spark.sql.catalog.lake.` prefix) | Trino property (`dataplatform/trino/catalog/lake.properties`) |
|---|---|---|---|
| Catalog name (isolation key: the `catalog_name` column of `iceberg_tables`) | `lake` | the Spark catalog name itself: `spark.sql.catalog.lake=org.apache.iceberg.spark.SparkCatalog` | `iceberg.jdbc-catalog.catalog-name=lake` (and the file name gives Trino catalog `lake`) |
| JDBC schema version | `V1` (adds the `iceberg_type` column, views) | `jdbc.schema-version=V1` (Iceberg's default is V0) | `iceberg.jdbc-catalog.schema-version=V1` (Trino's default is V1) |
| Database | `jdbc:postgresql://catalog-db:5432/iceberg_catalog` | `type=jdbc`, `uri=...`, `jdbc.user`, `jdbc.password` | `iceberg.catalog.type=jdbc`, `iceberg.jdbc-catalog.driver-class=org.postgresql.Driver`, `iceberg.jdbc-catalog.connection-url=...`, `iceberg.jdbc-catalog.connection-user`, `iceberg.jdbc-catalog.connection-password` |
| Warehouse | `s3://lakehouse/warehouse` | `warehouse=s3://lakehouse/warehouse` | `iceberg.jdbc-catalog.default-warehouse-dir=s3://lakehouse/warehouse` |
| S3 endpoint, path style | `http://minio:9000`, path-style on, region `us-east-1` | `io-impl=org.apache.iceberg.aws.s3.S3FileIO`, `s3.endpoint=http://minio:9000`, `s3.path-style-access=true`, `client.region=us-east-1`; keys of the `lake` user from `AWS_ACCESS_KEY_ID` / `AWS_SECRET_ACCESS_KEY` in the container environment (or `s3.access-key-id` / `s3.secret-access-key`); HTTP client: Iceberg 1.12.0 default `http-client.type=apache` (alternative `urlconnection`, to be set only if S3FileIO calls to MinIO fail) | `fs.s3.enabled=true` (legacy name `fs.native-s3.enabled`), `s3.endpoint=http://minio:9000`, `s3.path-style-access=true`, `s3.region=us-east-1`, `s3.aws-access-key`, `s3.aws-secret-key` |

Other Spark settings: `spark.sql.extensions=org.apache.iceberg.spark.extensions.IcebergSparkSessionExtensions` (MERGE INTO, CALL procedures), `spark.sql.defaultCatalog=lake`, `spark.sql.session.timeZone=UTC`. Table format version: both default to Iceberg v2 (Iceberg `TableMetadata.DEFAULT_TABLE_FORMAT_VERSION = 2`; Trino `format_version` default 2); the bronze DDL sets `format-version=2` explicitly.

**Who creates the catalog tables.** Trino builds Iceberg's `JdbcCatalog` with table creation switched off (`TrinoJdbcCatalogFactory`, third constructor argument `false`), and its docs say "The JDBC catalog requires the metadata tables to already exist". With V1 it still runs Iceberg's schema upgrade, which fails if `iceberg_tables` is missing. So the `catalog-db` init script creates both tables in the V1 layout (DDL copied from Iceberg 1.12.0 `JdbcUtil`, plus the `iceberg_type VARCHAR(5)` column). Spark's `jdbc.init-catalog-tables` (default true) then finds them and does nothing. Neither engine depends on the other having run first.

Sources: Trino <https://trino.io/docs/current/object-storage/metastores.html> (JDBC catalog), <https://trino.io/docs/current/object-storage/file-system-s3.html>, <https://trino.io/docs/current/connector/iceberg.html>; Trino source at tag 484 (`TrinoJdbcCatalogFactory`, `IcebergJdbcClient`, `FileSystemConfig`); Iceberg 1.12.0 source (`JdbcUtil`, `JdbcCatalog`, `S3FileIOProperties`, `AwsClientProperties`, `TableMetadata`); <https://iceberg.apache.org/docs/latest/jdbc/>, <https://iceberg.apache.org/docs/latest/aws/>, <https://iceberg.apache.org/docs/latest/spark-configuration/>.

**Not confirmed from docs** (taken from source code or to be proven in the build): the V0/V1 behaviour and `jdbc.schema-version` / `jdbc.init-catalog-tables` are not in the Iceberg JDBC docs page (read from `JdbcUtil` / `JdbcCatalog` 1.12.0); that the Spark catalog name becomes the JDBC `catalog_name` (Iceberg's `CatalogUtil.buildIcebergCatalog(name, ...)` path, proven in the build by listing tables from both sides); Trino `${ENV:...}` substitution in catalog files; neither doc page says anything about sharing one JDBC catalog between engines, and Trino warns that "The JDBC catalog may have compatibility issues if Iceberg introduces breaking changes in the future". Same pinned library on both sides is the mitigation.

## 4. Bronze tables

Namespace `lake.bronze`. Bronze keeps the source values; the only changes are empty string → NULL, explicit types for obviously typed columns (integers, booleans) and the convention columns of section 5. Both tables: Iceberg v2, Parquet (zstd, the Trino default), written by Spark.

### 4.1 `lake.bronze.isic_image_objects` (one row per image object, from `manifest.csv` + `manifest.meta.json`)

| Column | Type | Notes |
|---|---|---|
| `isic_id` | string, required | entity key (image), e.g. `ISIC_0024306` |
| `lesion_id` | string | entity key (lesion), e.g. `IL_7252831` |
| `patient_id` | string | entity key (patient), NULL for all 10,015 sample rows (the archive has none for this collection) |
| `object_uri` | string | `s3://raw/<object_key>` |
| `object_key` | string | as in the manifest |
| `bytes` | long | |
| `sha256` | string | of the image file |
| `content_type` | string | `image/jpeg` |
| `dataset_id` | string | short id of the source package, `isic2018_task3_train` (partition column) |
| `source_dataset` | string | as in the manifest, `ISIC 2018 Task 3 Training` |
| `licence`, `licence_level`, `attribution` | string | per record (D13) |
| convention columns | | section 5 |

Partition spec: `identity(dataset_id)` (owner decision 2). One partition on the sample; one per package once S7 adds packages.

### 4.2 `lake.bronze.isic_metadata` (one row per image, from `isic_metadata_collection66.csv`)

| Column | Type | Notes |
|---|---|---|
| `isic_id` | string, required | entity key |
| `lesion_id`, `patient_id` | string | entity keys (`patient_id` is not in the CSV: added as NULL so every table has the same keys) |
| `attribution`, `copyright_license` | string | |
| `age_approx` | int | 94 empty → NULL |
| `sex` | string | 47 empty → NULL |
| `anatom_site_1`, `anatom_site_2`, `anatom_site_3`, `anatom_site_special` | string | |
| `concomitant_biopsy`, `melanocytic` | boolean | `True` / `False` in the CSV |
| `diagnosis_1` | string, required on the sample | `Benign` 8,061 · `Malignant` 1,824 · `Indeterminate` 130 (partition column) |
| `diagnosis_2`, `diagnosis_3`, `diagnosis_confirm_type` | string | `diagnosis_3` NULL for 142 rows (vascular lesions) |
| `image_type` | string | |
| `pixels_x`, `pixels_y` | int | |
| `dataset_id` | string | partition column |
| convention columns | | section 5 |

Partition spec: `identity(dataset_id), identity(diagnosis_1)`. On the sample this gives 3 partitions of very different sizes, so pruning is visible: `WHERE diagnosis_1 = 'Malignant'` reads 1 partition (1,824 rows) instead of 10,015 rows. Mapping to the 7 HAM10000 class codes (nv, mel, bkl, bcc, akiec, vasc, df) is a silver job (S2), not bronze.

Pruning evidence (P2-LAKE-05): `EXPLAIN ANALYZE` of the filtered query vs the unfiltered one (input rows and files), plus `"isic_metadata$partitions"` and `"isic_metadata$files"`; saved under `dataplatform/docs/`.

## 5. Entity keys and `event_timestamp` (P2-LAKE-06, designed for Feast, D11)

**Entity keys**, same names and type (string) in bronze, silver and gold: `isic_id` (image; never NULL), `lesion_id` (lesion; may be NULL in other sources), `patient_id` (patient; NULL on the sample). Empty strings are stored as NULL. Planned Feast entities: `image` (join key `isic_id`), `lesion` (`lesion_id`), `patient` (`patient_id`).

**Convention columns** (amended 2026-12-17, owner decision 3 of the batch design): every bronze, silver and gold table has the entity keys, `event_timestamp`, `ingested_at`, `ingest_run_id` and `record_hash`. The per-file lineage columns (`source_file`, `source_file_sha256`, `source_package_sha256`) exist in **bronze only** (as built); silver and gold record lineage per write, at table level: the source tables and their snapshot ids are Iceberg snapshot summary properties of each commit (see [batch-design.md](batch-design.md) §3.5). Bronze columns:

| Column | Type (Iceberg / Spark / Trino) | Meaning |
|---|---|---|
| `event_timestamp` | `timestamptz` / `TimestampType` with session time zone UTC / `timestamp(6) with time zone` | when the fact became true at the source; always UTC, microseconds. Feast `timestamp_field`. |
| `ingested_at` | same type | when this row was first written to the lake (kept on re-runs that change nothing). Feast `created_timestamp_column` (tie-break when two rows share an `event_timestamp`). |
| `ingest_run_id` | string (UUID) | the run that last wrote the row |
| `source_file` | string | e.g. `manifest.csv`, `isic_metadata_collection66.csv` |
| `source_file_sha256` | string | sha256 of that file |
| `source_package_sha256` | string | sha256 of the zip (from `manifest.meta.json`) |
| `record_hash` | string | sha256 of the row's source columns; used to detect changed rows on re-ingest |

Archive data have no acquisition time (the metadata CSV and the ISIC API return no date per image or per collection; checked 2026-12-16), so `event_timestamp` needs a rule:

| | Option A: dataset release time (recommended) | Option B: ingestion time |
|---|---|---|
| Rule | `event_timestamp` = the publication instant of the dataset version the row comes from, one value per dataset, kept in a committed table `dataplatform/ingest/datasets.csv` (`dataset_id`, name, package URL, `released_at`, source of the date). Sample: `2018-08-14T00:00:00Z`, the publication date of the HAM10000 data descriptor (the same 10,015 images; Crossref, doi 10.1038/sdata.2018.161, day precision, midnight UTC by convention). Streams (S3) use the real event time of each change. | `event_timestamp` = the time the row was first ingested (`ingested_at`). |
| Point-in-time correctness | Correct meaning: a label is "known" from the day it was published. Training sets built with any later timestamp see it; a backfill does not move it. | Mixes load time with fact time: rebuilding the lake (e.g. S7 full reload on GKE) moves every timestamp, so the same training query returns different rows depending on when ingest ran. |
| Idempotence and reproducibility | Deterministic: the same input gives byte-identical rows, so a re-run has nothing to update. | Must be frozen at first insert (MERGE must never overwrite it); differs between local and cloud runs of the same data. |
| Cost | A one-line, sourced entry per dataset; someone must look up the date for every new package (S7). Every row of a package has the same timestamp, so no time spread in bronze. | Nothing to look up. |
| Risk | The chosen date is a convention (day precision; an earlier challenge release date may exist but is not citable here). | Silent leakage in point-in-time joins once data are reloaded. |

Decision (owner, 2026-12-16): **Option A**. The release instants live in `dataplatform/ingest/dataset_releases.csv` (`dataset_id`, `release_timestamp` in ISO 8601 UTC, `source`), one row per package; the ingest reads `event_timestamp` from it and fails if the package has no row. Sample row: `isic2018_task3_train`, `2018-08-14T00:00:00Z`, Crossref record of doi 10.1038/sdata.2018.161. A variant, if per-image dates are ever needed: the archive's per-image upload time, which the public API does not return today.

Time zone rule: all timestamps are stored as UTC instants (`timestamptz`); Spark sessions set `spark.sql.session.timeZone=UTC`; no `timestamp without time zone` columns in any layer. Bronze is not partitioned by time (one value per dataset); silver/gold tables fed by streams may use `day(event_timestamp)`.

## 6. Idempotent ingest

Two steps, both re-runnable, run by make targets in the `spark` image:

1. **Objects** (`dataplatform/ingest/upload_images.py`, boto3): for each manifest row, `HEAD raw/<object_key>`; skip when the object exists with the same size and the same `sha256` user metadata; otherwise upload with that metadata and an S3 SHA-256 checksum. Also uploads the three sidecar files the same way. Prints `uploaded / skipped / failed` and exits non-zero on any failure or if the manifest and bucket counts differ. Second run: `uploaded 0`.
2. **Tables** (`dataplatform/spark/jobs/bronze_isic.py`, Spark): read the manifest and metadata CSV from the read-only mount, build the rows with `record_hash`, create the tables if missing (DDL with partition spec), then compute the **delta**: source rows whose `(isic_id, record_hash)` is not already in the table (left anti join). If the delta is empty, no write happens (so no new snapshot). Otherwise `MERGE INTO ... ON t.isic_id = s.isic_id WHEN MATCHED THEN UPDATE` (all columns except `ingested_at`) `WHEN NOT MATCHED THEN INSERT`. Logs rows in source, inserted, updated, unchanged, and the snapshot id. Second run: `inserted 0, updated 0`, snapshot count unchanged.

Rejected alternative: dynamic partition overwrite. It is idempotent for content, but it rewrites every partition and adds a snapshot on every run, and cannot show "0 rows added" as directly.

## 7. Which engine writes bronze

**Spark writes, Trino reads.** Reasons: Spark is the batch engine of S2 (R-L4), so the catalog wiring is proven once and reused; `MERGE INTO` with Iceberg's Spark extensions is mature; the same Iceberg library as Trino's. Alternative considered: PyIceberg (much lighter, about 200 MB instead of a 1 GB driver), but its SQL catalog is a separate implementation of the JDBC catalog layout and its V1 (`iceberg_type`) compatibility with the Java catalog is unverified; kept as the fallback writer if Spark memory becomes the problem. Trino can also write (it supports MERGE), and is used only to prove the reverse direction for P2-LAKE-02 (a table created by Trino is listed by Spark).

## 8. Memory plan (estimates; measured with `docker stats --no-stream` in the build step)

| Service | Setting | Container limit | Expected idle | Expected under load |
|---|---|---:|---:|---:|
| MinIO | default | 1 GB | 150-250 MB | 300-500 MB (upload) |
| catalog-db | `shared_buffers=64MB` | 256 MB | 30-60 MB | < 100 MB |
| Trino | JVM `-Xmx1536M` (explicit, replaces the image's RAM-percentage default), `query.max-memory-per-node=512MB`, `query.max-memory=512MB` | 2.5 GB | 0.8-1.3 GB | ~2 GB |
| Spark job | `local[2]`, `spark.driver.memory=1g` | 2 GB | not running | 1.2-1.6 GB |
| minio-init | one-shot | none | exits | |
| **Total** | | | **~1.2-1.6 GB** (Trino idle, no job) | **~3.5-4.3 GB** (job running, Trino idle), within the 4-5 GB budget |

If the measured peak passes 5 GB: lower Trino to `-Xmx1G` first, then stop Trino during Spark jobs (the make target can do it).

## 9. Trino catalog and saved queries

```text
dataplatform/trino/
├── etc/            config.properties, jvm.config, node.properties, log.properties
│   └── catalog/    lake.properties (secrets as ${ENV:...})
└── queries/        01_images_per_dataset.sql, 02_diagnosis_distribution.sql, 03_licence_summary.sql
```

| Query | Content |
|---|---|
| per dataset | images, bytes, distinct lesions per `dataset_id` / `source_dataset` from `isic_image_objects` |
| diagnosis | count and share per `diagnosis_1`, `diagnosis_3` from `isic_metadata` |
| licence | count per `licence`, `licence_level`, `attribution` from `isic_image_objects` |

Run with the CLI inside the container (mounted read-only at `/opt/queries`), e.g. `make -C dataplatform query Q=01_images_per_dataset`, which runs `docker compose ... exec trino trino --catalog lake --file /opt/queries/01_images_per_dataset.sql`. The exact commands for screenshots go into `dataplatform/README.md`.

## 10. Proof for P2-SET-02 (each profile starts only its own services)

1. `make -C dataplatform up PROFILE=lake`, then `docker compose -p milk10k-data ps -a`: exactly `minio`, `catalog-db`, `trino` running and `minio-init` exited (0); no `spark` container.
2. `make -C dataplatform status` shows the same list.
3. `make -C dataplatform down PROFILE=lake`: all lake containers removed; `docker ps -a --filter label=com.docker.compose.project=milk10k-data` is empty; named volumes kept (`docker volume ls`).
4. For `batch`, `stream`, `orchestration`, `features`: `make up PROFILE=<name>` starts no container (`ps -a` empty afterwards). If Compose exits non-zero with "no service selected" for an empty profile, the Makefile prints "no services in profile <name> yet" and exits 0, so the behaviour is documented, not an error.
5. Phase 1 project `milk10k` untouched: `docker compose -p milk10k ps` unchanged before and after.

## 11. Risks and fallback

| Risk | Mitigation | Trigger for the fallback |
|---|---|---|
| Spark and Trino do not see the same tables (catalog name, schema version, warehouse, S3 settings) | Same Iceberg 1.12.0 on both sides; the four settings of section 3 set explicitly; catalog tables created by the init script; if S3FileIO calls fail, set `http-client.type` explicitly before any fallback | Fallback order (owner decision 4): **JDBC catalog** → **Iceberg REST catalog** → **Delta Lake + Hive Metastore** (spec D3). Leave JDBC when **3 h of active work** on P2-LAKE-02 pass without both engines seeing each other's tables. The REST catalog (backed by the same PostgreSQL) is time-boxed to **2 h active**; if it does not work by then, switch to Delta Lake + Hive Metastore. Each switch is recorded in the checklist's decision log. |
| AWS SDK v2 default checksums / chunked encoding vs MinIO | Current MinIO release (2026-12) | Trino: `s3.chunked-encoding-enabled=false`; Iceberg: `s3.checksum-enabled` settings; only if uploads or commits fail |
| Non-root MinIO cannot write its volume | Image mount point is `0777` (section 1) | One-shot chown container, documented |
| Memory peak above 5 GB | Explicit heaps and container limits (section 8) | Lower Trino heap, then stop Trino during Spark jobs |
| Chainguard digest no longer pullable (Q5) | Digest recorded; image kept in the local cache | Re-pin to the current `latest`, record in [versions.md](versions.md) |
| Spark image download (~1 GB) | Logged as passive waiting | none |

## 12. As built (B1, B2; 2026-12-16)

What differs from, or adds to, the sections above:

- **No `grep`, `sed` or `curl` in the MinIO server image** (it has `bash`, coreutils and `mc`). The health check and `init.sh` use bash pattern matching only. The first health check used `grep` and failed with exit 127; fixed.
- **`mc admin user add` reads the secret from stdin** when it is not given as an argument: proven by the self-check in `init.sh` (the `lake` user lists both buckets right after creation).
- **`lake` user limits (proven):** read, write and delete in `raw` and `lakehouse`; `mc mb lake/forbidden` → `Access Denied`; `mc admin info lake` → `Access Denied`; `mc ls lake` shows only the two buckets.
- **Catalog tables:** created by `dataplatform/catalog-db/initdb/01-iceberg-jdbc-catalog-v1.sql` (DDL copied from Iceberg 1.12.0 `JdbcUtil`), owned by the catalog database user; both engines write rows with `catalog_name = lake` and `iceberg_type = TABLE`.
- **S3FileIO HTTP client:** the Iceberg 1.12.0 default (`http-client.type=apache`) worked against MinIO on the first run; no override set.
- **Trino table locations:** tables created by Trino get a random suffix (`iceberg.unique-table-location` default `true`), e.g. `warehouse/smoke/created_by_trino-<uuid>/`; Spark-created tables use `warehouse/<namespace>/<table>/`. Kept as default: bronze, silver and gold are written by Spark.
- **Trino config:** `dataplatform/trino/etc/` replaces the image's whole `/etc/trino`. Removed from the image default: the 2 GB in-memory file-system cache (`cache-manager-memory.properties`) and the heap of 80% of container RAM; set `-Xmx1536M`, `query.max-memory(-per-node)=512MB`. Only catalog `lake` is loaded (no tpch, tpcds, memory, jmx).
- **Spark logs:** the image ships `log4j2.properties` at WARN; job output stays readable.
- **Smoke namespace:** `lake.smoke` (tables `created_by_spark`, `created_by_trino`) is kept as the target of `make -C dataplatform catalog-check`, which is re-runnable (tables replaced).
- **`make config` validates only** (`config --quiet`): printing the model would show the credentials interpolated from `.env`.
- **`make up` waits** (`up -d --wait`) until MinIO, catalog-db and Trino are healthy and `minio-init` has exited 0; `up` for a profile without services prints a message and starts nothing; `up PROFILE=lake` refuses to start while a required variable is empty in `.env` (names listed, values never printed).

## 13. As built (B3-B8; 2026-12-17)

- **Release reference file:** `dataplatform/ingest/dataset_releases.csv` (`dataset_id`, `source_dataset`, `release_timestamp`, `source`), read by `dataplatform/ingest/releases.py` (standard library; refuses a missing dataset, a duplicate id, an empty field or a timestamp that is not UTC with `Z`). The bronze job also checks that `manifest.meta.json` and every manifest row name the same `source_dataset` as the release row. No date is in code.
- **`record_hash`** covers the source columns, `dataset_id` and `event_timestamp`; the lineage columns (`ingested_at`, `ingest_run_id`, `source_file*`, `source_package_sha256`) are left out, so they describe the run that last changed the row and a new manifest file alone does not rewrite unchanged rows. NULLs are hashed as a marker distinct from the empty string.
- **Spark 4.1 MERGE whose source reads the target:** the delta (source rows not yet in the table) is a left-anti join against the target table. Used as the MERGE source it failed with `[INTERNAL_ERROR] ... No plan for TableReference[...] lake.bronze.isic_image_objects`. Fixed by `localCheckpoint(eager=True)` on the delta, which cuts its lineage to the target (and fixes its content before the merge). First run after the fix: 10,015 rows into each table, one snapshot each (operation `append`, because the target was empty).
- **Required columns:** the job rebuilds each frame with the table's schema (`createDataFrame(..., verifySchema=True)`), so a NULL in a `NOT NULL` column (keys, convention columns) stops the job before any write; integer and boolean columns are validated before the cast.
- **Upload:** `dataplatform/ingest/upload_images.py` runs in the Spark job image (boto3 1.45.1 installed from `spark/requirements.txt` with hashes). First run: 10,018 objects (10,015 images + 3 package files, 2,774,931,299 bytes) in 44 s, 16 threads; second run: 0 uploaded, 10,018 skipped (HEAD: size + `sha256` metadata).
- **Data files on the sample:** `isic_image_objects` 1 file (864 KiB); `isic_metadata` 3 files, one per `diagnosis_1` partition (371 KiB, 90 KiB, 17 KiB). Pruning: [partition-pruning.md](partition-pruning.md).
- **Saved queries** are in `dataplatform/trino/queries/` (mounted at `/opt/queries`), screenshot helpers in `dataplatform/trino/checks/` (`/opt/checks`). They read `lake.bronze` only; `lake.smoke` is test-only (target of `make catalog-check`).
- **Bucket listing:** `make -C dataplatform lake-ls` runs `dataplatform/minio/ls.sh` on the MinIO image as the user `lake`; `head` was replaced by a read loop (SIGPIPE, exit 141, under `pipefail`).
- **Memory (real ingest, `docker stats --no-stream` every ~4 s, 64 samples):** peak total 2,517 MiB during the second bronze job (Spark 1,109, Trino 939, MinIO 443, catalog-db 26); per-service maxima Trino 1,219, Spark 1,120, MinIO 533, catalog-db 26 MiB. Fresh idle 904 MiB (Trino 761, MinIO 125, catalog-db 19). Within the 4-5 GB budget; no heap change needed.
- **Profiles:** `up PROFILE=lake` starts `minio`, `minio-init` (exits 0), `catalog-db`, `trino` and never `spark` (profile `lake-jobs`); `down` leaves 0 containers and 0 networks, volumes kept; `batch`, `stream`, `orchestration`, `features` start nothing yet.
- **Spec Q6, console part (answered 2026-12-17 from the owner's screenshots):** after login at `http://127.0.0.1:18111` the Chainguard MinIO console is the "Object Store, Community Edition" object browser, not an empty stub. It lists both buckets (`lakehouse`, `raw`), shows each bucket's access (PRIVATE), size and object count (`raw`: 2.6 GiB, 10,018 objects; `lakehouse`: 1.4 MiB, 36 objects), and browses prefixes: `raw/isic2018/task3/train/` with the images, `lakehouse/warehouse/bronze/` with both table folders, `isic_image_objects/` with `data/` and `metadata/`. Create Bucket, Upload and Rewind are shown; no admin pages (users, policies, metrics) in the menu, so user and policy work stays with `mc` (`minio/init.sh`). Screenshots: [console](images/lake-minio-console.png), [warehouse](images/lake-minio-console-warehouse.png), [bronze](images/lake-minio-console-bronze.png). The advisory part of Q6 (which 2026 MinIO advisories the Chainguard build fixes) stays unverified.
- **Screenshots** are in [images/](images/) (PNG only; see its README). The Makefile sets `--no-print-directory`, so `make -C dataplatform …` does not print the checkout path. The hygiene check (`scripts/check_repo_hygiene.py`) allows images in `dataplatform/docs/images/` (owner's exception, 2026-12-17).
- **Open for S2, closed 2026-12-17:** the ingest's changed-row path (MERGE `WHEN MATCHED THEN UPDATE`, `updated > 0`) had not run on real data in S1. `make -C dataplatform bronze-change-test` now runs it on copies of the package files in `lake.bronze_test`: one changed metadata value gives `updated 1`, one new snapshot, `ingested_at` kept and the new `ingest_run_id`, the other 10,013 rows untouched (16 checks pass; batch-design.md section 11).
