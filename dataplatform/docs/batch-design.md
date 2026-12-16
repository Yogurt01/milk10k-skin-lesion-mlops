# Batch design: Spark bronze → silver → gold, clinic-db JDBC join, GX

Status: **approved by the owner with the decisions in section 9** (2026-12-17); **built** on branch `batch-quality` (not merged) (as-built notes in section 11). Versions are in [versions.md](versions.md); host ports follow [ports.md](ports.md); the lake it builds on is in [lake-design.md](lake-design.md).

Goal of the stage: on the local sample (ISIC 2018 Task 3 training, 10,015 images), Spark turns bronze into cleaned silver tables, joins a synthetic clinic database read over JDBC, builds gold feature tables keyed by entity + `event_timestamp`, computes image statistics, and GX gates silver with a checkpoint that returns a pass/fail exit code. Plans and timings of a broadcast join are saved as Catalyst evidence.

```mermaid
flowchart LR
  subgraph batch["Compose profile: batch (= lake services + clinic-db)"]
    MINIO[("MinIO")]
    CAT[("catalog-db")]
    TRINO["Trino"]
    CLIN[("clinic-db<br/>PostgreSQL, synthetic")]
  end
  subgraph jobs["one-shot jobs (Spark job image, make targets)"]
    SEED["clinic seed<br/>(fixed random seed)"]
    SILVER["silver job"]
    STATS["image statistics<br/>(mapInPandas, Pillow)"]
    GOLD["gold job"]
    GX["GX checkpoint<br/>exit 0 / 1 / 2"]
  end
  SEED --> CLIN
  BRONZE[("lake.bronze.*")] --> SILVER
  CLIN -- "JDBC (read-only user)" --> SILVER
  SILVER --> S[("lake.silver.*")]
  MINIO -- "raw images" --> STATS --> S
  S --> GX
  S --> GOLD --> G[("lake.gold.*")]
  TRINO --> S
  TRINO --> G
```

## 0. Facts found in Part A that shape the design

| Finding | Evidence | Consequence |
|---|---|---|
| The sample has **2 exact duplicate images**: 10,015 distinct `isic_id`, 10,013 distinct `sha256`. Pairs `ISIC_0024366` = `ISIC_0029861` (lesion `IL_3323234`) and `ISIC_0024777` = `ISIC_0029938` (lesion `IL_5595575`); same lesion, same labels, same age, sex and site. | manifest.csv, sha256 column (2026-12-17) | Dedup by `sha256` is real work: silver keeps 10,013 images, the 2 dropped rows go to a duplicates table (section 3.2). |
| Images per lesion: 1 → 5,514 lesions, 2 → 1,423, 3 → 490, 4 → 34, 5 → 5, 6 → 4 (7,470 lesions). | manifest.csv | Lesion-level gold features aggregate 1-6 images; a train/test split must be by lesion (noted for phase 3). |
| One lesion has images whose sex/age/site/diagnosis disagree. | metadata CSV | Lesion-level gold takes the value of the canonical image (lowest `isic_id`) and counts disagreements; a GX expectation reports it (`mostly`). |
| `diagnosis_3` has 8 values; mapped to HAM10000's 7 codes they reproduce the published HAM10000 counts exactly (nv 6,705 · mel 1,113 · bkl 1,099 · bcc 514 · akiec 327 = 197 SCC NOS + 130 solar/actinic keratosis · vasc 142 · df 115). | bronze, saved query 02 | The mapping is a committed reference table, not code (section 3.2). |
| The Spark image runs **Python 3.10.12**, Java 17.0.21, py4j 0.10.9.9. Newest wheels for 3.10: numpy 2.2.6, pandas 2.3.3, pyarrow 25.0.1, Pillow 12.3.0 (Pillow 13, numpy 2.5, pandas 3.x and pyarrow 26 need ≥ 3.11). | image, PyPI | Libraries are pinned to the last 3.10 versions (section 1). |
| Image statistics cost **~21 ms per image** (600×450 JPEG decode + all statistics of section 4.2, one core, p95 22 ms; 300 images). | benchmark in a throwaway venv, 2026-12-17 | ~3.5 min on 1 core, ~1 min of compute on 4 cores for the sample (section 4.3). |

## 1. Versions (details and sources in versions.md)

| Component | Version | Why |
|---|---|---|
| GX Core (`great-expectations`) | **1.25.0** (2026-11-12) | newest; its `spark` extra allows `pyspark>=2.3.2,<4.2`, so Spark 4.1.4 is inside the supported range; Spark 4 support since 1.19.0 (2026-07-13, "[FEATURE] Spark 4 support (#11969)") |
| Pillow | 12.3.0 | newest with Python 3.10 wheels |
| numpy / pandas / pyarrow | 2.2.6 / 2.3.3 / 25.0.1 | newest for Python 3.10; PySpark 4.1.4 needs pandas ≥ 2.2.0, pyarrow ≥ 15.0.0, numpy ≥ 1.21 (its `sql` extra) |
| psycopg (binary) | 3.3.10 | clinic seed now, CDC writer in S3 |
| PostgreSQL for clinic-db | 18.7-alpine3.25, **same digest as catalog-db** | one image to pin and re-pin; no feature of 19 is needed. Logical replication (S3) is in 18. |

**GX maintenance (finding).** GX Core is maintained and open source: Apache-2.0; the GitHub repository moved from `great-expectations/great_expectations` (now answers "Moved Permanently") to `fivetran/great_expectations` (same repository, created 2017, not archived, last push 2026-12-15). Background: FICO acquired GX Cloud (announced by GX on 2026-05-06), and Fivetran announced on 2026-05-13 that it becomes steward of the GX Core open-source project and community. Release activity: 12 releases in the last six months (1.18.2 on 2026-06-26 to 1.25.0 on 2026-11-12, roughly every two weeks). Risk to watch: a new steward may change direction; the pinned version keeps working regardless, and the fallback (GX via Trino SQL, then plain SQL checks) is in section 8.

## 2. clinic-db (OLTP source)

**Spec conflict and proposal.** P2-BAT-02 (this stage) reads clinic-db over JDBC, but its seed and writer are P2-STR-01 (S3). Proposal: **this stage builds the schema and a deterministic static seed; S3 adds the continuous writer, `wal_level=logical`, the publication and the Debezium user.** P2-STR-01 keeps "continuous writer + logical replication"; its "seed" part is done here and reused. Recorded in the Decision log when approved.

### 2.1 Service

| Item | Value |
|---|---|
| Service | `clinic-db`, PostgreSQL 18.7 (catalog-db digest), database `clinic`, schema `clinic` |
| Profiles | `[batch, stream]` (S3 adds `stream` usage; one service definition) |
| Host port | `127.0.0.1:${CLINIC_DB_PORT:-18010}` → 5432 (already planned in ports.md) |
| Volume | named `clinic-db-data` |
| Limits | `shared_buffers=64MB`, `mem_limit 256m` (like catalog-db) |
| Credentials (`.env` only; names in `.env.example`) | `CLINIC_DB_USER` / `CLINIC_DB_PASSWORD` (owner of schema `clinic`, used by the seed and later the writer); `CLINIC_READER_USER` / `CLINIC_READER_PASSWORD` (SELECT only; the only user Spark gets). S3 adds `CLINIC_CDC_USER` / `CLINIC_CDC_PASSWORD` (REPLICATION). The reader role is created by an init script that reads the variables from the environment (no secret on a command line or in a committed file). |

### 2.2 Schema (all tables `COMMENT 'SYNTHETIC: generated by dataplatform/clinic/seed.py, fixed seed; not real patient data'`)

| Table | Columns (PK first) | Notes |
|---|---|---|
| `clinic.patients` | `patient_id text PK` (`PT_000001`), `sex text` (from the ISIC lesion), `birth_year int`, `fitzpatrick_skin_type smallint` (1-6), `data_origin text NOT NULL DEFAULT 'synthetic'`, `created_at`, `updated_at timestamptz NOT NULL` | one synthetic patient per group of 1-3 real lesions with the same `sex` and `age_approx` (so demographics never contradict ISIC) |
| `clinic.lesions` | `lesion_id text PK` (real `IL_…`), `patient_id text NOT NULL FK`, `body_site text` (from ISIC `anatom_site_1`), `first_seen_at`, `created_at`, `updated_at` | all 7,470 real lesions |
| `clinic.visits` | `visit_id bigint PK` (identity), `patient_id FK`, `visit_at timestamptz NOT NULL`, `visit_type text` (`first`, `follow_up`), `created_at`, `updated_at` | 1-3 visits per patient, between 2015-01-01 and 2018-06-30 UTC (before the release instant 2018-08-14) |
| `clinic.lesion_observations` | `observation_id bigint PK`, `visit_id FK`, `lesion_id FK`, `isic_id text UNIQUE` (real), `diameter_mm numeric(4,1)`, `itch bool`, `bleeding bool`, `changed_recently bool`, `observed_at timestamptz NOT NULL`, `created_at`, `updated_at` | one observation per real image, except **about 2 % of images with no observation** (images "not seen at this clinic"), so the join has a real unmatched side to reconcile |

For CDC later (stated now, enabled in S3): every table has a primary key (Debezium keys) and `updated_at`, kept current by a `BEFORE UPDATE` trigger created now (the S3 writer then cannot forget it; the seed sets explicit values); deletes are hard deletes (Debezium tombstones); `REPLICA IDENTITY DEFAULT` (PK) unless S3 needs before-images (`FULL`); `wal_level=logical`, publication `clinic_cdc` and the CDC role are added in S3 (a `wal_level` change needs a restart, so it is not set on a profile S2 also uses unless the owner prefers to set it now, question 3).

### 2.3 Seed

- `dataplatform/clinic/seed.py` (psycopg; runs in the Spark job image, `make -C dataplatform clinic-seed`), reads the real keys and demographics from the read-only sample (`manifest.csv`, metadata CSV), uses `random.Random(SEED)` with a committed constant seed and a fixed time anchor (no `now()`), and writes all four tables in **one transaction** with `COPY`.
- Idempotent: table `clinic.seed_info(seed, input_sha256, row_counts jsonb, seeded_at)`; when seed and input hash match, the script prints the counts and writes nothing; otherwise `TRUNCATE ... RESTART IDENTITY` and reload. Re-run: 0 rows written.
- Values: diameter log-normal clipped to 2-40 mm; itch/bleeding/changed with small fixed probabilities; skin type mostly I-III. **Synthetic clinic values are independent of the diagnosis on purpose:** they carry no medical signal and must never be used to claim a model improvement. This is stated in schema comments, the README and the gold table comments, and silver/gold carry `clinic_data_origin = 'synthetic'`.
- Counts are fixed by the seed and printed by the script (`patients`, `lesions = 7,470`, `visits`, `observations ≈ 98 % of 10,015`); they are recorded in the as-built notes after the first run.

## 3. Silver (P2-BAT-01, P2-BAT-02)

Namespace `lake.silver`, written by Spark, read by Trino. Iceberg v2, Parquet zstd.

### 3.1 Tables

| Table | Grain, key | Built from | Partition |
|---|---|---|---|
| `silver.isic_images` | one row per unique image: `(dataset_id, isic_id)` | `bronze.isic_metadata` ⋈ `bronze.isic_image_objects` on `(dataset_id, isic_id)` (inner; both 10,015, must match 1:1), cleaned, deduplicated | `identity(dataset_id)` |
| `silver.isic_image_duplicates` | one row per dropped image | dedup step | none |
| `silver.clinic_observations` | one row per observation: `observation_id` | JDBC: `lesion_observations` ⋈ `visits` ⋈ `patients` (+ `lesions`) | `years(observed_at)` |
| `silver.image_clinical` (**the P2-BAT-02 joined table**) | one row per silver image: `(dataset_id, isic_id)` | `isic_images` LEFT JOIN `clinic_observations` on `isic_id` | `identity(dataset_id)` |
| `silver.image_stats` | one row per image content: `(dataset_id, isic_id)` + `sha256` | raw objects in MinIO (section 4.2) | `identity(dataset_id)` |

### 3.2 Cleaning rules (`silver.isic_images`)

- Types from bronze are kept; strings are trimmed, empty → NULL (already in bronze).
- `sex`: `male` / `female` / NULL (47 NULL); `age_approx`: int, NULL kept (94), values outside 0-100 → job fails (GX also checks).
- `anatom_site_general`: `anatom_site_1` in lower snake case (`trunk`, `lower_extremity`, `upper_extremity`, `head_neck`, `anogenital`, NULL for 241); `anatom_site_2`, `anatom_site_special` kept as detail.
- **Diagnosis hierarchy**, from a committed reference table `dataplatform/spark/reference/diagnosis_map.csv` (`diagnosis_3` or `diagnosis_2` → `diagnosis_ham7`, `diagnosis_milk11`, `is_malignant`, source of the mapping): `diagnosis_1` kept (`Benign` / `Malignant` / `Indeterminate`), plus `diagnosis_ham7` (7 HAM10000 codes, reproduces the published counts) and `diagnosis_milk11` (the phase 1 model's 11 classes: Nevus → NV, Melanoma NOS → MEL, Pigmented benign keratosis → BKL, BCC → BCC, Solar or actinic keratosis → AKIEC, Vascular → VASC, Dermatofibroma → DF, **SCC NOS → open, question 2**). The vascular rows have no `diagnosis_3`: the map keys on `diagnosis_2` there. A value missing from the map stops the job (no silent "other").
- `is_malignant`: from `diagnosis_1` (`Indeterminate` → NULL), not from the map, so the two can be cross-checked by GX.
- `licence`, `licence_level`, `attribution`, `object_uri`, `bytes`, `sha256`, `pixels_x/y` carried over (licence kept per record, D13).

**Dedup rules and the stats that are logged:**

1. By key `(dataset_id, isic_id)`: bronze guarantees uniqueness; the job checks it again (expected 0).
2. By content `sha256` (across all datasets): rows sharing a `sha256` form a group; the row with the lowest `isic_id` is kept, the others go to `silver.isic_image_duplicates` (`isic_id`, `duplicate_of_isic_id`, `sha256`, `same_lesion`, `same_labels`, `reason='exact_sha256'`). Sample: 2 groups, 2 rows dropped, both same lesion and same labels.
3. Near-duplicates (same picture re-encoded) are **reported, not dropped**: `image_stats.dhash` (64-bit difference hash) groups with Hamming distance 0, counted in the run summary.

Logged as one JSON line per run (and kept in the run summary): `bronze_rows`, `dup_key_rows`, `dup_sha256_groups`, `dup_sha256_rows_dropped`, `near_dup_groups`, `silver_rows` (sample: 10,015 → 10,013).

### 3.3 JDBC read and join (P2-BAT-02)

- Spark reads clinic-db with the read-only user: `spark.read.format("jdbc")` with `url=jdbc:postgresql://clinic-db:5432/clinic`, `driver=org.postgresql.Driver` (driver jar already in the image), `fetchsize=1000`, `partitionColumn=observation_id`, `numPartitions=2`, bounds from a `min/max` query; each table read separately, so the join runs in Spark (and the Catalyst evidence can show the JDBC scan with `PushedFilters`).
- Join keys: `clinic_observations.isic_id = isic_images.isic_id` (images); consistency check `clinic.lesion_id = image.lesion_id` (must be equal where matched; counted, and a GX expectation).
- Observations of images dropped as duplicates are re-pointed to the kept `isic_id` only if no observation exists for it; otherwise counted as `matched_to_duplicate`.
- **Reconciliation printed and checked by the job (exit 1 on mismatch):**
  - `image_clinical rows = isic_images rows` (left join keeps every image; 10,013);
  - `isic_images rows = matched + images_without_observation`;
  - `clinic observations = matched + matched_to_duplicate + orphan_observations` (orphans: `isic_id` not in bronze; expected 0);
  - `distinct lesions in clinic = 7,470 = distinct lesions in bronze`.

### 3.4 Idempotent writes

- One shared helper module (`spark/jobs/lake_merge.py`), moved out of `bronze_isic.py` (bronze then uses it too): rows with `record_hash` (sha256 of the business columns + `event_timestamp`; lineage columns excluded), left-anti delta on `(key, record_hash)` + `localCheckpoint`, `MERGE ... WHEN MATCHED THEN UPDATE` (all but `ingested_at`) `WHEN NOT MATCHED THEN INSERT`, and for silver also `WHEN NOT MATCHED BY SOURCE AND t.dataset_id = <ds> THEN DELETE` (rows whose source disappeared). An empty delta and no deletions → no write, no snapshot. Re-run: `inserted 0, updated 0, deleted 0`, same snapshot ids (the S1 proof, repeated for every silver and gold table).
- Rejected: `INSERT OVERWRITE` per partition (one new snapshot every run, cannot prove "nothing changed").

### 3.5 Convention check (P2-LAKE-06 on silver)

Every silver table has the entity keys (`isic_id`, `lesion_id`, `patient_id`, as applicable), `event_timestamp timestamptz NOT NULL`, `ingested_at`, `ingest_run_id`, `record_hash`. Lineage: bronze names source files; silver and gold name their **source tables and snapshot ids** instead (`source_tables`, e.g. `lake.bronze.isic_metadata@4456616162412144717`); see question 4.

**How `event_timestamp` is set per table:**

| Table | `event_timestamp` |
|---|---|
| `isic_images`, `isic_image_duplicates`, `image_stats` | the dataset release instant (from bronze; image bytes and labels are facts of the release) |
| `clinic_observations` | `greatest(observation.updated_at, visit.updated_at, patient.updated_at, lesion.updated_at)`: the time the newest of the flattened values became true at the source (seed: `created_at = updated_at = visit_at`) |
| `image_clinical` | matched: `greatest(isic event_timestamp, clinic event_timestamp)`; unmatched: the isic `event_timestamp`. Components kept as `isic_event_timestamp`, `clinic_event_timestamp`. |

**Why this is safe for point-in-time retrieval:** Feast (S6) picks, per entity, the newest feature row with `event_timestamp ≤` the label's timestamp. With `greatest(...)` no value in a row is newer than the row's `event_timestamp`, so no future value can leak into a training example. The price is conservative: a combined row is invisible before its newest component existed (e.g. a 2016 observation joined to a 2018 release is available only from 2018-08-14). On the sample, the release (2018-08-14) is later than every synthetic visit (≤ 2018-06-30), so every combined row has the release instant; once the S3 writer updates clinic rows in 2026, those rows get the update time. Consequence for training sets: label timestamps must be on or after the release instant (documented for S6). JDBC reads only the current clinic state; history of changes comes from CDC in S3.

## 4. Gold (P2-BAT-03)

Namespace `lake.gold`. **Versioned, insert-only**: key = entity key + `event_timestamp`; a new row is appended only when the feature `record_hash` differs from the entity's latest row (so history stays for point-in-time joins, and a re-run writes nothing).

### 4.1 Feature tables

| Table | Feast entity (S6) | Features |
|---|---|---|
| `gold.image_features` | `image` (join key `isic_id`) | metadata: `age_approx`, `sex`, `anatom_site_general`, `diagnosis_confirm_type`, `pixels_x/y`, `bytes`; image statistics (4.2); clinic (synthetic): `diameter_mm`, `itch`, `bleeding`, `changed_recently`, `days_since_first_visit`; `lesion_id`, `patient_id` as attributes |
| `gold.lesion_features` | `lesion` (`lesion_id`) | `n_images`, `n_observations`, `n_visits`, `site`, means of the image statistics over the lesion's images, `max_diameter_mm`, `any_bleeding`, `days_followed`, `n_metadata_conflicts` |
| `gold.patient_features` (synthetic) | `patient` (`patient_id`) | `n_lesions`, `n_visits`, `age_at_last_visit`, `fitzpatrick_skin_type`, `days_since_first_visit` |
| `gold.image_labels` | not a feature view: the label source for training sets | `diagnosis_1`, `diagnosis_ham7`, `diagnosis_milk11`, `is_malignant` |

Labels are kept out of the feature tables so that a feature view can never leak the target. `event_timestamp` of an aggregate = `greatest` of its inputs' `event_timestamp` (same reasoning as 3.5). Partitions: `image_features` and `image_labels` by `dataset_id`; lesion and patient tables unpartitioned on the sample (≤ 7,470 rows), revisited in S7. All gold tables carry the convention columns and table comments with the licence (CC-BY-NC for ISIC-derived columns) and the "synthetic" note.

### 4.2 Image statistics

Computed once per image content into `silver.image_stats` (incremental: only `(isic_id, sha256)` pairs not yet in the table are computed, so a re-run computes 0 images and the full set on GKE can be done in chunks).

- **Statistics** (`stats_version = 1`): width, height, aspect ratio, file bytes; mean and std of R, G, B; luminance mean and std; HSV saturation mean; sharpness (variance of the 4-neighbour Laplacian of luminance); dark-border ratio (share of pixels with luminance < 20 in a 20-pixel frame: dermoscope vignetting); 64-bit difference hash (near-duplicates). Images larger than 1024 px on the long side are decoded with Pillow's JPEG draft mode to ≤ 1024 px first, so statistics are comparable across packages and the cost per image is bounded (the sample is 600×450: unchanged).
- **How:** `mapInPandas` over `silver.isic_images(isic_id, sha256, object_key)` repartitioned into 16 parts; each Python worker opens one boto3 client to MinIO (user `lake`), GETs the object, verifies its sha256, decodes with Pillow, computes with numpy. Same code reads GCS-backed MinIO on GKE. Plain Python functions (`image_stats.py`) hold the maths, so they are unit-tested without Spark.

### 4.3 Expected runtime and memory

| Where | Estimate |
|---|---|
| Sample, laptop | compute 10,015 × 21 ms = 210 s on 1 core; job at `local[4]`: **~1.5-3 min** including MinIO reads (2.8 GB) and Spark overhead |
| Memory of that job | JVM driver ~1.2 GB + 4 Python workers × ~200-250 MB (pandas, pyarrow, Pillow) ≈ **2.2-2.4 GB**; container limit raised from 2 GB to 3 GB |
| Full set on GKE (S7) | ~100 GB of JPEG ≈ 350k-400k images (more if smaller, fewer if larger); with draft mode ≈ 25-60 ms per image → **2.5-6.5 CPU-hours**, i.e. **10-25 min on 16 executor cores** (estimate, unverified; measured in S7) |

## 5. Catalyst and joins (P2-BAT-04)

- **Queries:** (a) the silver join `isic_images ⋈ clinic_observations` (JDBC side) and (b) `image_stats ⋈ isic_images ⋈ diagnosis_map` (a tiny reference table).
- **Variants**, each run 5 times, median reported: (1) AQE off, `autoBroadcastJoinThreshold=-1` → SortMergeJoin with two exchanges; (2) AQE off, `broadcast()` hint → BroadcastHashJoin, no shuffle of the big side; (3) AQE on, no hint → show the adaptive plan (`AdaptiveSparkPlan isFinalPlan=true`) and whether it converts to a broadcast join at runtime.
- On 10k rows the timings are noise-sized, so each variant also runs on an **amplified copy** (silver rows × 50 ≈ 500k, generated in memory, nothing written to the lake) where the shuffle cost is measurable.
- **Capture:** `explain("formatted")` text for each variant; `explain("extended")` once (parsed, analyzed, optimized, physical: the Catalyst phases from the lesson); the JDBC scan's `PushedFilters`; timings with `time.perf_counter()` around a `write.format("noop")` action (no lake write); Spark UI is not published, so metrics come from the plan text and timings.
- **Saved in** `dataplatform/docs/catalyst-joins.md` (plans in collapsible blocks, a timing table, the conclusion).

## 6. GX (P2-GX-01)

**Where it runs: inside a Spark job, on Spark DataFrames read from the Iceberg tables** (GX Spark datasource, DataFrame asset, whole-DataFrame batch). Why: same engine and image as the pipeline (one `spark-submit` per Airflow task in S4), no second connection path, expectations run where the data are (S5 on GKE too). Alternative kept as fallback: GX on SQL through Trino (`great-expectations[trino]`, SQLAlchemy), lighter, but a second engine in the gate.

**Exit codes for the Airflow gate (S4):** `0` all suites pass; `1` at least one expectation failed (data problem); `2` the checkpoint could not run (configuration or runtime error). Airflow treats any non-zero as failure and the log says which; the job also prints a one-line JSON summary.

**Project files:** `dataplatform/quality/` holds the suites as Python code (`suites.py`, reviewed and unit-tested), the checkpoint runner `run_checkpoint.py` and the fault injector. The GX context is file-based, created at run time in the reports folder; GX analytics are switched off (`GX_ANALYTICS_ENABLED=False`, to confirm in the build). **Data Docs and validation results are written outside git** to `${DP_REPORTS_DIR}` (a new `.env` variable, a folder outside the repo, mounted read-write at `/reports`; `DP_DATA_DIR` stays read-only). Evidence committed: `dataplatform/docs/gx-results.md` (summary tables of one passing and one failing run, generated from the result JSON) and two Data Docs screenshots under `docs/images/`.

**Suites on silver:**

| Suite | Expectations |
|---|---|
| `silver_isic_images` | row count = bronze rows − dropped duplicates (10,013, passed in as a parameter); `isic_id` not null, unique, matches `^ISIC_\d{7}$`; `lesion_id` matches `^IL_\d{7}$`; `(dataset_id, isic_id)` unique; `sha256` unique, matches `^[0-9a-f]{64}$`; `diagnosis_1` in {Benign, Malignant, Indeterminate}; `diagnosis_ham7` in the 7 codes, not null; `diagnosis_milk11` in the 11 codes, not null; `age_approx` between 0 and 100 (NULL allowed); `sex` in {female, male} (NULL ≤ 1 %); `bytes` > 0; `pixels_x`, `pixels_y` between 100 and 10,000; `licence` in {CC-0, CC-BY, CC-BY-NC}; `event_timestamp` not null |
| `silver_clinic_observations` | `observation_id` unique; `isic_id` unique, not null; `diameter_mm` between 1 and 100; `observed_at` ≤ the release instant on the sample; `clinic_data_origin` = `synthetic` |
| `silver_image_clinical` | row count = `silver_isic_images` row count; `patient_id` not null for ≥ 95 %; image `lesion_id` = clinic `lesion_id` where both present; `event_timestamp` ≥ `isic_event_timestamp` |
| `silver_image_stats` | one row per silver image; channel means and stds in [0, 255]; width, height > 0; `dhash` not null |

**Failing case without touching real silver:** `make -C dataplatform gx-fail` runs `quality/inject_faults.py`, which copies the silver tables into a throw-away namespace **`lake.gx_faults`** (CTAS) and applies fixed, documented corruptions: 5 duplicated `isic_id`s, 10 NULL `diagnosis_ham7`, 3 `age_approx = 150`, 2 malformed `sha256`, 1 unknown licence. The same checkpoint then runs with `--namespace gx_faults` and must exit 1; the target treats exit 1 as the expected outcome and fails otherwise, then drops the namespace. **The readable report:** the Data Docs page of that run (each failed expectation with column, observed value, unexpected count and a sample of unexpected values) and the printed summary table (suite, expectation, column, unexpected count, examples).

## 7. Tests (A7)

| Test | Where it runs | What |
|---|---|---|
| Pure logic (no Spark) | host, phase 2 environment (section 10) | diagnosis map (complete, reproduces the 7 HAM10000 counts on a fixture), dedup selection (lowest `isic_id` wins, same-lesion flag), reconciliation arithmetic, `event_timestamp` rule (`greatest`), seed determinism (same seed → same rows and hash; counts), image statistics on a tiny generated image (known means, Laplacian of a flat image = 0, dHash of identical images equal) |
| Spark logic | **in the Spark job image** (Java 17), `make -C dataplatform test-spark`, local SparkSession with a local Hadoop Iceberg catalog in `/tmp` (no MinIO, no catalog-db) | cleaning and dedup on small DataFrames, the shared MERGE helper (insert, update, delete, no-op without a snapshot), join reconciliation with unmatched rows on both sides, gold versioning (unchanged features → no new row) |
| GX suites | in the image | each suite passes a clean fixture and fails a fixture with one known fault |
| **Ingest changed-row path (Open from S1)** | real stack, throw-away namespace | the bronze job gets `--namespace` (default `lake.bronze`) and `--source-root`. `make -C dataplatform bronze-change-test` copies the three package files (not the images) of the sample to a temp folder inside the container, runs bronze into `lake.bronze_test` (10,015 inserted), changes one metadata value and removes one manifest row in the copy, runs again (expects `updated 1`, `inserted 0`, one new snapshot, `ingested_at` kept and `ingest_run_id` changed for that row), restores the row (expects `inserted 1`), runs a fourth time (expects nothing written), then drops `lake.bronze_test`. The real sample and `lake.bronze` are not touched. |

Phase 1 tests stay where they are; phase 2 tests stay in `dataplatform/tests/` (spec §3.4).

## 8. Make targets, services, memory, risks

**Services added:** `clinic-db` (profiles `batch`, `stream`). The lake services get profile `batch` too (`profiles: [lake, batch]`), so `make -C dataplatform up PROFILE=batch` starts the whole S2 stack and `down PROFILE=batch` stops it; `lake` keeps working alone. The Spark job service is reused (profile `lake-jobs`, image rebuilt with the new locked requirements and a new tag `milk10k-data/spark:4.1.4-iceberg1.12.0-b2`).

**Make targets (names):** `clinic-seed`, `clinic-check`, `clinic-shell`, `silver`, `image-stats`, `gold`, `batch` (silver → image-stats → gold), `gx`, `gx-fail`, `catalyst`, `bronze-change-test`, `test` (host), `test-spark` (image), `lock` (section 10), `check-lock`.

**Memory plan** (measured S1 values where they exist; checked with `docker stats --no-stream` in the build):

| Service | Setting | Limit | Expected |
|---|---|---:|---:|
| MinIO | unchanged | 1 GB | 0.15-0.55 GB (reads during image statistics) |
| catalog-db | unchanged | 256 MB | ~0.03 GB |
| Trino | unchanged (`-Xmx1536M`) | 2.5 GB | 0.8-1.3 GB |
| clinic-db | `shared_buffers=64MB` | 256 MB | 0.03-0.08 GB |
| Spark job | `local[4]`, driver 1 GB (image statistics), `local[2]` for the other jobs | 3 GB | 1.1-2.4 GB |
| **Total** | | | **idle ~1.0 GB; peak ~4.0-4.4 GB** during image statistics; within the 4-6 GB budget |

GX runs as its own `spark-submit`, never in the same process as the image statistics, so the peaks do not add up. If the peak passes 5.5 GB: `local[2]` for image statistics first, then stop Trino during that job.

**Risks and fallbacks:**

| Risk | Fallback (in order) |
|---|---|
| GX 1.25 fails on Spark 4.1 DataFrames from Iceberg | GX through Trino SQL (`great-expectations[trino]`) → GX on a pandas copy of silver (sample only, documented) |
| Image statistics too slow or too much memory | draft mode for large images; `local[2]`; smaller statistic set (drop HSV and dHash) locally, full set on GKE (S5/S7) |
| `WHEN NOT MATCHED BY SOURCE` not supported by Iceberg 1.12 on Spark 4.1 | explicit `DELETE ... WHERE key NOT IN (source keys)` in the same job (two snapshots on a change, none on a no-op) |
| Python 3.10 is past upstream end of life (October 2026); Ubuntu 22.04 keeps patching its `python3.10` package under LTS support [verify the end date] | stay on 3.10 for S2 (all needed wheels exist); if a library needs ≥ 3.11, install a uv-managed CPython 3.12 in the image and set `PYSPARK_PYTHON` (PySpark 4.1 supports 3.10-3.13 [verify]) |
| JDBC from Spark to clinic-db (network, driver) | driver 42.7.15 already in the image; both on the project network; fallback: read through Trino's PostgreSQL connector (adds a catalog) |
| Gold versioning makes Trino queries return several rows per entity | a view per table with the latest row (`gold.*_latest`), created by the gold job |

## 9. Owner decisions (2026-12-17)

1. **clinic-db split as proposed:** schema + fixed-seed synthetic seed in this stage; the continuous writer and logical replication in the CDC stage. `wal_level` stays at the default now.
2. **`Squamous cell carcinoma, NOS` → `AKIEC`** (HAM10000 groups Bowen's disease / intraepidermal carcinoma under `akiec`). Silver keeps the original diagnosis text; the class mapping lives in a versioned reference file with the rationale per row; no mapping in code.
3. **Lineage is table-level, not per row:** each silver and gold write records its source tables and their snapshot ids as Iceberg snapshot summary properties (session setting `spark.sql.iceberg.snapshot-property.<key>`, read by Iceberg's `SparkWriteConf.extraSnapshotMetadata`). The per-file lineage columns are dropped from silver and gold; bronze stays as built. lake-design.md §5 amended.
4. **`DP_REPORTS_DIR`** (outside the repo) holds GX reports; the name is in `.env.example`.
5. **About 2 % of images get no clinic observation;** silver uses a left join from images and the reconciliation reports matched and unmatched counts.
6. **uv project approved:** `dataplatform/pyproject.toml` + committed `uv.lock`, environment `dataplatform/.venv`, hashed export for the image, make targets `lock` and `check-lock`.
7. **Python version (owner, Part B step B0):** Python 3.10 is end-of-life (final release 3.10.22, October 2026), so the job image is to run Python 3.12 (phase 1's minor) with Spark 4.1.4, Java 17 and the pinned jars, time-boxed to 1 h active; fallback: keep 3.10 and record the risk.

## 10. Python environment for phase 2 (addendum)

**Today.** Phase 2 has no environment of its own:

- Host-side scripts (`dataplatform/ingest/fetch_isic_sample.py`, `releases.py`, `upload_images.py`) are standard-library only on the host and run with the system `python3` (3.14.4); `upload_images.py` needs boto3 and runs in the Spark job image.
- Phase 2 tests run with phase 1's interpreter: `serving/.venv/bin/python -m pytest dataplatform/tests` (Python 3.12.3, pytest 9.2.0); ruff is phase 1's (`serving/.venv/bin/ruff`, 0.17.4) with the root `pyproject.toml` settings (`target-version = "py312"`), although the jobs run on Python 3.10 (hence a `# noqa: UP017` in `bronze_isic.py`).
- Container: `dataplatform/spark/requirements.txt` (boto3 and dependencies, hashed) compiled with `uv pip compile --python-version 3.10` from `requirements.in`, installed with `pip --require-hashes`.

This works for stdlib-only tests but not for S2: the new tests need numpy, Pillow, pandas, GX and PySpark, and nothing may be installed into `serving/.venv`.

**Proposal: one uv project for phase 2.**

- `dataplatform/pyproject.toml` + `dataplatform/uv.lock` (committed); the environment is `dataplatform/.venv` (ignored by the existing `**/.venv` rule; to check, otherwise one `.gitignore` line). `serving/.venv` is never used or changed again by phase 2.
- `requires-python = "==3.10.*"`, the same minor version as the Python of the pinned Spark image (3.10.12), so the lock has **one version per package for host and container** (a range such as `>=3.10` would let uv fork: numpy 2.2.6 for 3.10 and 2.5.x for 3.12, and host tests would test other versions than the jobs run). uv already provides CPython 3.10.21 on this host.
- Dependencies: runtime (`boto3`, `great-expectations`, `pillow`, `numpy`, `pandas`, `pyarrow`, `psycopg[binary]`); group `spark` = `pyspark==4.1.4` (host only: the image has PySpark in `/opt/spark/python`, and its py4j 0.10.9.9 is the version the lock resolves); group `dev` = `pytest`, `ruff` (same versions as phase 1's, so both lint runs agree). `[tool.uv] package = false` (jobs are scripts, not a package).
- **Containers get the same locked versions** by export, not by running uv in the image: `uv export --frozen --no-dev --no-group spark --no-emit-project -o spark/requirements.txt` writes a hashed requirements file (every line has `--hash=sha256:...`), and the Dockerfile keeps `pip install --require-hashes -r requirements.txt`. No uv binary in the image, no network resolution at build time, and the Docker build cache only changes when the lock changes. Make targets: `lock` (`uv lock` + export) and `check-lock` (export again and `diff` with the committed file; fails when they drift; for P2-ORC-03 in CI). `spark/requirements.in` is removed.
- Host commands: `uv sync --project dataplatform` (creates `dataplatform/.venv`), `uv run --project dataplatform pytest dataplatform/tests`, `uv run --project dataplatform ruff check dataplatform`.
- Spark-based tests run **in the job image**, not on the host: the host has Java 25, Spark 4.1 supports Java 17 and 21 [verify], and the image has the exact Spark jars (Iceberg runtime, driver). `pyspark` in the host environment is there for imports, type checks and editor support.
- Ruff and pytest configuration: `dataplatform/pyproject.toml` gets `[tool.pytest.ini_options]` (test path `tests`). Option for the owner: a `[tool.ruff]` section with `extend = "../pyproject.toml"` and `target-version = "py310"` would make ruff check phase 2 code against the Python it runs on (removes the `noqa`), and phase 1's `make lint` would then apply that target to `dataplatform/` files only. Without a `[tool.ruff]` section, ruff ignores the file and nothing changes for phase 1.

**Proof that the planned set resolves** (`uv lock` with uv 0.12.5 on 2026-12-17, in a scratch copy; nothing installed into any environment): **57 packages, no conflict**, `requires-python ==3.10.*`, using CPython 3.10.21. Resolved versions of the main packages:

| Package | Locked | Package | Locked |
|---|---|---|---|
| great-expectations | 1.25.0 | pyspark (group `spark`) | 4.1.4 |
| pandas | 2.3.3 | py4j | 0.10.9.9 (= the image's) |
| pyarrow | 25.0.1 | numpy | 2.2.6 |
| pillow | 12.3.0 | scipy (GX) | 1.15.3 |
| psycopg, psycopg-binary | 3.3.10 | pydantic (GX) | 2.14.4 |
| boto3 | 1.45.1 (unchanged from S1) | altair (GX) | 6.2.2 |
| pytest (group `dev`) | 9.2.0 | ruff (group `dev`) | 0.17.4 |

`uv export` for the image (no dev, no `spark` group): 47 packages, all hashed, no pyspark, py4j, pytest or ruff. The proposed `pyproject.toml`:

```toml
[project]
name = "milk10k-dataplatform"
version = "0.1.0"
description = "Phase 2 data platform jobs (Spark job image and host-side tests)"
requires-python = "==3.10.*"   # same minor as the Python of the pinned Spark 4.1.4 image
dependencies = [
    "boto3==1.45.1",
    "great-expectations==1.25.0",
    "pillow==12.3.0",
    "numpy==2.2.6",
    "pandas==2.3.3",
    "pyarrow==25.0.1",
    "psycopg[binary]==3.3.10",
]

[dependency-groups]
# PySpark ships inside the Spark image (/opt/spark/python); the PyPI wheel of the same version is for the host only.
spark = ["pyspark==4.1.4"]
dev = ["pytest==9.2.0", "ruff==0.17.4"]

[tool.uv]
package = false
default-groups = ["dev", "spark"]
```

Not committed yet: the project file and lock are added in the build step after approval (B1), together with the regenerated `spark/requirements.txt`.

## 11. As built (2026-12-17)

- **B0, Python 3.12 (done in about 4 min active, inside the 1 h time-box):** job image `milk10k-data/spark:4.1.4-iceberg1.12.0-py3.12` = Spark 4.1.4 base (Java 17.0.21, jars unchanged) + CPython 3.12.14 (uv) in `/opt/venv` with the locked packages; `PYSPARK_PYTHON` and `PYSPARK_DRIVER_PYTHON` set; GX analytics off (`GX_ANALYTICS_ENABLED=False`). Proof: driver and workers on 3.12.14, pandas UDF and Iceberg write in a local session; on the lake: `make catalog-check` passes, `make ingest` re-run → uploaded 0 / skipped 10,018, both bronze tables `inserted 0, updated 0, unchanged 10,015`, merge skipped, snapshot ids unchanged (`3001572839725395812`, `4456616162412144717`). The uv project is pinned to `==3.12.*`; section 10's 3.10 lock is superseded. The `# noqa: UP017` in `bronze_isic.py` is gone (`datetime.UTC`).

- **B1, clinic-db (P2 S2 decision 1):** service `clinic-db` (PostgreSQL 18.7, same digest as the catalog, profiles `batch` and `stream`, port 18010 on 127.0.0.1, 256 MB), schema `clinic` (`patients`, `lesions`, `visits`, `lesion_observations`, `seed_info`; primary keys, foreign keys, `updated_at` triggers for the CDC stage), read-only role from `CLINIC_READER_*` created on first start. Seed `clinic/seed.py`, seed 2026, version 1: patients 4,986, lesions 7,470, visits 8,128, observations 9,812; 203 images (2.0 %) without observation. Reproducible: a second run writes nothing; a forced reload gives the same counts and the same table checksums (md5 of the ordered rows: patients `b11fd966…`, lesions `5246737e…`, visits `908c3e48…`, observations `d7b02572…`). `make clinic-check`: the reader can SELECT, INSERT is refused (`permission denied`). `wal_level` stays at the default.
- **B2/B3, silver:** `spark/jobs/silver.py` with `lake_merge.py` (shared with bronze) and `batch_rules.py` (pure rules, host-tested). Dedup: 2 sha256 groups, 2 rows dropped into `silver.isic_image_duplicates` (same lesion, same labels), 10,013 kept; no duplicate keys. Diagnosis map `reference/diagnosis_map.csv` v1 (8 rows, rationale per row, SCC NOS -> AKIEC per decision 2); the 7 HAM10000 class counts are reproduced (nv 6,703 after dedup, akiec 327). JDBC with the read-only account, observations and visits in 2 partitions. Reconciliation: 10,013 images = 9,810 matched + 203 without; 9,812 clinic rows = 9,810 + 2 on dropped duplicates + 0 orphans; 0 lesion mismatches. Observations on dropped duplicates are counted, not moved to the kept image. Lineage (decision 3): snapshot properties `job`, `ingest-run-id`, `source-tables` (for example `lake.bronze.isic_metadata@4456616162412144717,lake.bronze.isic_image_objects@3001572839725395812,reference/diagnosis_map.csv v1`); no per-file columns in silver or gold. Run summaries go to `DP_REPORTS_DIR/runs/` (the job user, uid 185, gets write access by ACL: `make reports-dir`).
- **Image statistics:** `spark/jobs/image_stats.py`, `mapInPandas` with boto3, sha256 checked; 10,013 images in 89 s of compute on `local[4]` (8.9 ms per image; the Part A estimate was 21 ms on one core); 37 dHash groups with 82 images (near-duplicates, logged only). Incremental: a re-run computes 0.
- **B4, gold:** 4 tables via `append_versions` (insert-only versions). `trino-check C=convention_check`: all 9 silver and gold tables have `event_timestamp timestamp(6) with time zone NOT NULL`, an entity key, the 3 lineage columns and 0 per-file columns (P2-LAKE-06 re-checked). One lesion (`IL_0082869`, 4 images) has conflicting demographics: `n_metadata_conflicts = 1`. `gold.patient_features` covers the 4,952 patients with at least one observation.
- **B5, Catalyst:** [catalyst-joins.md](catalyst-joins.md). Broadcast hint vs sort-merge: 3.5 to 7.7 times faster (medians); AQE alone converts the JDBC join at run time but keeps a sort-merge join for the 8-row map because of `spark.sql.adaptive.nonEmptyPartitionRatioForBroadcastJoin` (checked with the ratio at 0).
- **B6, GX:** suites in `quality/suites.py` (43 expectations on 4 tables; row counts as suite parameters), one checkpoint per table (GX 1.x passes one DataFrame per checkpoint run), all in one command whose exit code (`exit_code`, unit-tested) is 0 only when all four pass, 1 when any fails, 2 when one cannot run (shown at the close: clean silver 0, `lake.gx_faults` 1), file context and Data Docs in `DP_REPORTS_DIR/gx/`. Clean silver passes (exit 0); `lake.gx_faults` fails with 6 failed expectations covering all 5 injected faults (exit 1), then it is dropped. [gx-results.md](gx-results.md). Data Docs are served by `make gx-docs` on `127.0.0.1:18212`, so screenshots show no file path.
- **B7, changed-row test (deviation from section 7):** bronze never deletes a row that leaves the source (it keeps what it received; silver deletes), so "remove a manifest row, then restore it -> `inserted 1`" cannot happen as written. The test instead starts without one image, then restores it and changes one value (`inserted 1`, `updated 1`), runs unchanged (nothing written), and removes the image again (row kept, exit 1 because bronze no longer matches the manifest). The bronze job got `--namespace`; the default is unchanged. Added at the stage close: the "bronze rows differ from the manifest" check counts only the `dataset_id` being ingested (it was scoped from the start); run 5 proves it: a second dataset (3 images, release row in a temp copy of the release file) exits 0 while the first dataset still misses a source row, and the first dataset's 10,015 rows keep their `record_hash`, `ingest_run_id` and `ingested_at` (21 of 21 checks).
- **B8, idempotency:** `make batch` on unchanged input: every merge skipped, `computed 0`, `appended_versions 0`; the snapshot count and current snapshot of all 9 tables identical before and after (`trino-check C=silver_gold_snapshots`).
- **B9, memory:** peak total 2.9 GiB during image statistics (Spark 1.6, Trino 1.1, MinIO 0.3 GiB), 2.4 / 2.5 GiB during `gx` / `gx-fail`, 3.9 GiB during `catalyst` (Spark 2.6 GiB, 2 GB driver): inside the 4-6 GB budget.
- **Tests:** host 48 passed, 6 skipped (Spark); in the job image 54 passed (`make test-image`: pytest exported in a `test` group; this folder mounted read-only).
