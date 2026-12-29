# Batch and data quality: Spark, clinic-db and GX

Bronze becomes cleaned, deduplicated silver tables, joined with a small outpatient database (`clinic-db`, PostgreSQL, read over JDBC). Silver then becomes versioned gold feature tables keyed by entity and `event_timestamp`. Great Expectations (GX Core) validates silver. Design and as-built notes: [batch-design.md](batch-design.md).

**clinic-db is synthetic.** A fixed-seed script ([clinic/seed.py](../clinic/seed.py)) generates its patients, visits and observations around the real ISIC image and lesion ids: no real patient data and no medical signal. Every clinic table and column says so (`data_origin = 'synthetic'`).

## Run it

Needs `env` and `fetch-sample` once ([quick start](../README.md#quick-start)). The job containers run as uid 185; `reports-dir` creates `DP_REPORTS_DIR` and gives that uid write access with an ACL, so the host needs `setfacl` (Ubuntu package `acl`).

```bash
make -C dataplatform demo-batch    # bronze, clinic seed, silver, image statistics, gold, GX pass, GX fail
make -C dataplatform stop-batch
```

`demo-batch` runs, in order:

```bash
make -C dataplatform spark-image      # only when the job image of the current commit is missing
make -C dataplatform reports-dir      # DP_REPORTS_DIR for GX reports and run summaries (outside the repository)
make -C dataplatform up PROFILE=batch # lake services + clinic-db (schema and read-only account on first start)
make -C dataplatform ingest           # bronze; nothing changes when the lake demo ran before
make -C dataplatform clinic-seed      # synthetic records, fixed seed; a re-run writes nothing
make -C dataplatform clinic-check     # seed unchanged; the Spark account can read but not write
make -C dataplatform batch            # silver, image statistics, gold (each re-runnable: no change, no snapshot)
make -C dataplatform gx               # GX on silver: exit 0 = pass, 1 = failed expectation, 2 = error
make -C dataplatform gx-fail          # corrupted copy in lake.gx_faults: expects exit 1, then drops it
```

`batch` is `silver`, `image-stats` and `gold` in that order; each can run alone. On an earlier run on the sample (laptop, 2 local cores; image statistics 4): silver about 30 s, image statistics 1 min 43 s on the first run (10,013 images, 8.9 ms per image) and nothing to compute afterwards, gold about 22 s, `gx` about 22 s, `gx-fail` about 48 s. Fresh-clone times: [docs index](README.md#fresh-clone-run).

## Targets

| Target | What it does |
|---|---|
| `silver` | bronze -> `silver.isic_images` (cleaning, diagnosis map from [reference/diagnosis_map.csv](../reference/diagnosis_map.csv), dedup by sha256), `silver.isic_image_duplicates`, `silver.clinic_observations` (JDBC, read-only account), `silver.image_clinical` (left join); reconciles the counts and stops on a mismatch; prints the dedup statistics |
| `image-stats` | `silver.image_stats` from the images in MinIO (sha256 checked; size, colour, luminance, saturation, sharpness, dark border, dHash); only new images are computed |
| `gold` | `gold.image_features`, `gold.lesion_features`, `gold.patient_features`, `gold.image_labels`: insert-only, one row per entity and feature state |
| `gx`, `gx-fail`, `gx-results`, `gx-docs` | GX checkpoints, one per silver table, in one command (`quality/run_checkpoint.py`): it exits 0 only when all four pass, 1 when any expectation of any table fails (after all four ran), 2 when a checkpoint cannot run; this is the gate for the orchestration stage; summary of the last two runs into [gx-results.md](gx-results.md); Data Docs served on <http://127.0.0.1:18212/index.html> |
| `catalyst` | join plans and timings with and without a broadcast join -> [catalyst-joins.md](catalyst-joins.md) |
| `bronze-change-test` | the bronze ingest's changed-row path in the throw-away namespace `lake.bronze_test`, and that the "bronze rows differ from the manifest" check is per `dataset_id`: ingesting a second dataset exits 0 and leaves the first dataset's rows untouched (21 checks) |
| `query Q=04_gold_image_features` (`05`..`07`) | one saved query per gold table; `trino-check C=convention_check`, `C=silver_gold_snapshots` |
| `clinic-reseed` | truncate the clinic tables and reload the seed, after a stream run has added rows; run it with the stream stack stopped or the connector removed (`cdc-reset`) |

## Tables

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

## Evidence

These numbers and the screenshots describe the seeded clinic state (`make -C dataplatform clinic-reseed` restores it). The stream writer adds rows to clinic-db; [orchestration.md](orchestration.md) shows the counts on that live state.

| Item | Evidence |
|---|---|
| Bronze -> silver, cleaning and dedup | `spark/jobs/silver.py`; the run log prints `dup_sha256_groups 2`, `dup_sha256_rows_dropped 2`, `silver_images 10013`; `silver.isic_image_duplicates` |
| JDBC source joined into silver | `clinic-db/initdb/`, `clinic/seed.py`; reconciliation in the run log: 10,013 images = 9,810 matched + 203 without observation; 9,812 clinic rows = 9,810 matched + 2 on dropped duplicates + 0 orphans |
| Gold feature tables | `spark/jobs/gold.py`; `trino/queries/04..07`; `trino-check C=convention_check` |
| Catalyst and broadcast join | [catalyst-joins.md](catalyst-joins.md) |
| Data quality (GX) | `quality/`; [gx-results.md](gx-results.md); exit codes: clean silver 0, corrupted copy 1 |
| Idempotency | re-running `batch` writes nothing: same snapshot ids for all nine silver and gold tables (`trino-check C=silver_gold_snapshots`) |
| Tests | `make -C dataplatform test` (host), `make -C dataplatform test-image` (Spark test image: the job image plus pytest, Spark tests included), `make -C dataplatform bronze-change-test` |

## Screenshots

The GX reports come from `make -C dataplatform gx-docs` (Data Docs on <http://127.0.0.1:18212/index.html>, served from `DP_REPORTS_DIR` on `127.0.0.1`, so the browser shows no file path; Ctrl-C stops it): the newest `silver-...` run of `silver_isic_images` for the pass, the newest `gx_faults-...` run for the fail. The gold query is `make -C dataplatform query Q=04_gold_image_features` (also `05` to `07`).

| What it shows | File |
|---|---|
| GX Data Docs, all validation runs: the clean run passes on all four tables, the fault run fails on `isic_images` | [batch-gx-overview.png](images/batch-gx-overview.png) |
| GX passing report: `silver_isic_images` on clean silver, 21 of 21 expectations | [batch-gx-pass.png](images/batch-gx-pass.png) |
| GX failing report: `silver_isic_images` on `lake.gx_faults`, 6 of 21 failed, with unexpected values | [batch-gx-fail.png](images/batch-gx-fail.png) |
| `make gx-fail` in the terminal: failed expectations and the expected exit 1 | [batch-gx-fail-terminal.png](images/batch-gx-fail-terminal.png) |
| Gold query in Trino (`04_gold_image_features`) | [batch-gold-query.png](images/batch-gold-query.png) |

