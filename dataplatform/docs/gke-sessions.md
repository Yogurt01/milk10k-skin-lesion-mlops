# GKE sessions: cost log

One row per session in the Google Cloud project of the GKE block ([gke-design.md](gke-design.md), steps in [gke-runbook.md](gke-runbook.md)). The cost of a session is read from Billing (Reports, this project, gross cost before credits) at least 24 h after it, because billing data arrives with a delay. Until then the cell says so.

Trial credit ends 2027-02-28. The last session of the block ends by 2027-02-21.

**Budget.** `milk10k-dp-usd100`: monthly, scoped to this project, USD 100 (shown in the billing account's currency, VND), alerts at 25, 50, 90 and 100 % of actual spend and at 100 % of forecast spend, credits excluded. Billing records costs with a delay of up to 24 h, so the alert reports a forgotten cluster late; only the teardown prevents it.

| What it shows | File |
|---|---|
| Billing, Budgets & caps: `milk10k-dp-usd100` scoped to the project, its alert thresholds and spend | [gke-budget.png](images/gke-budget.png) |
| Billing, Reports: this project's cost by service for December so far (₫241,572), no savings | [gke-billing-2026-12.png](images/gke-billing-2026-12.png) |

| Date | Session | Created or changed | Leftover check | Cloud Build | Cost |
|---|---|---|---|---|---|
| 2026-12-25 | base, images, snapshot transfer (no cluster) | base root: 26 resources (below); the transfer agent's bucket roles changed (2 added, 1 removed); 4 images; transfer job `isic-snapshot` | clean after the base apply, after the builds and at the end of the session | 4 builds, about 8 build-minutes (free tier: 2,500 a month); 2 failed Airflow attempts, about 1 more minute | in the 2026-12-25 total below |
| 2026-12-25 | session 1: first cluster, 14:09 to 14:37 UTC, about 0.45 cluster-hours, node plan `full` | cluster root: 4 resources (below), destroyed at the end; in the cluster: Spark Operator, Airflow, MinIO, airflow-db, two volumes of 20 and 5 GiB (deleted before the destroy) | clean before the apply and after the destroy | none | in the 2026-12-25 total below |
| 2026-12-25 | preparation for session 2 (no cluster) | sample package in the landing bucket (10,018 objects); Airflow image `3.4.1-py3.12-6954a79` | clean at the end | 1 build, 36 s | in the 2026-12-25 total below |
| 2026-12-25 | session 2, stopped after the apply: 16:11 to 16:28 UTC, about 0.27 cluster-hours, Spot 0 h, node plan `full` | cluster root: 4 resources, destroyed; nothing deployed in the cluster | clean before the apply and after the destroy | none | in the 2026-12-25 total below |
| 2026-12-28 | session 2: 13:56 to 16:02 UTC, about 2.11 cluster-hours, Spot 0.25 h, node plan `full` | cluster root: 4 resources, destroyed at the end; in the cluster: Spark Operator, Airflow, MinIO, catalog-db on `dp-catalog`, Valkey, clinic-db, airflow-db, volumes of 20, 5 and 5 GiB (deleted before the destroy); in the lake bucket: the run's reports and the first catalog dump (3 files, 31,230 bytes) | clean before the apply and after the destroy | none | in the December total below; estimate about $1.0 for the cluster |
| 2026-12-28 | preparation for session 3 (no cluster) | Spark and Feast images `38f5fcb` (the full-set jobs; the Feast image carries `lake_session.py` again) | clean at the end | 2 builds, 1 min 29 s and 2 min 16 s | in the December total below |
| 2026-12-28 | session 3: 17:23 to 19:55 UTC, about 2.53 cluster-hours, Spot about 2.2 h, node plan `full`; stopped by the 2 h unpack rule | cluster root: 4 resources, destroyed at the end; in the cluster: Spark Operator, MinIO, catalog-db on `dp-catalog`, Valkey, clinic-db, volumes of 20 and 5 GiB (deleted before the destroy); in the lake bucket: 581,007 unpacked objects (113,999,998,423 bytes) under `raw/isic_archive/`, 291 markers, the second catalog dump. Requests on the lake bucket: 581,320 object writes, 646,689 lists, 643,525 metadata reads | clean before the apply and after the destroy | 1 build (`spark` `c1deaa1`, 1 min 57 s) | in the December total below; estimate about $1.1 for the cluster plus about $6.1 of Class A and $0.4 of Class B operations |
| 2026-12-29 | preparation for session 3b (no cluster) | Spark image `d14950e` (no-progress watchdogs in the unpack job and the full-set Spark drivers; the lake bucket mounted without `implicit-dirs`) | clean before the session | 1 build, 1 min 54 s | partly in the December total below, to be completed |
| 2026-12-29 | session 3b: 06:43 to 08:40 UTC, about 1.95 cluster-hours, Spot about 1.3 h, node plan `full` | cluster root: 4 resources, destroyed at the end; in the cluster: Spark Operator, MinIO, catalog-db on `dp-catalog`, Valkey, clinic-db, volumes of 20 and 5 GiB (deleted before the destroy); in the lake bucket: `summary.json` of the unpack check, the full-set bronze and silver tables under `warehouse/` (164,232,907 bytes), the third catalog dump. Requests on the lake bucket: 39 object writes, 1,819 lists, 1 move, 180,365 metadata reads, 4,896 object reads; on the landing bucket 37 writes and lists | clean before the apply and after the destroy | 1 build in the session (`spark` `91e6a1d`, 1 min 25 s) | partly in the December total below, to be completed; estimate about $0.9 for the cluster and the Spot node, about $0.01 of Class A and $0.07 of Class B operations |
| 2026-12-29 | after session 3b | `ISIC_images.zip` (114,077,787,431 bytes) deleted from the landing bucket, after the in-pod unpack check passed; the metadata Parquet stays | clean after the destroy | none | storage about $2.3 a month less |
| 2026-12-29 | preparation for session 4 (no cluster) | nothing in the cloud: the stream manifests, the Flink operator values and the session script (runbook step 15), tested on a local minikube cluster; the catalog dump of session 3b downloaded once to test the catalog reset on a local copy | clean at the end | none | none |
| 2026-12-29 | session 4a: 09:55 to 10:42 UTC, about 0.77 cluster-hours, Spot 0 h, node plan `full` | cluster root: 4 resources, destroyed at the end; in the cluster: MinIO, Kafka, Apicurio, the Flink Kubernetes Operator 1.16.1, two FlinkDeployments, volumes of 20 and 10 GiB (deleted before the destroy); nothing written to the buckets | clean before the apply and after the destroy | none | partly in the December total below, to be completed; estimate about $0.3 for the cluster |
| 2026-12-29 | session 4b: 14:22 to 15:48 UTC, about 1.44 cluster-hours, Spot about 0.3 h, node plan `full` | cluster root: 4 resources, destroyed at the end; in the cluster: Spark Operator, MinIO, catalog-db on `dp-catalog`, Valkey, clinic-db, Kafka, Apicurio, Debezium Connect, the Flink Kubernetes Operator, two FlinkDeployments, the writer and the freshen consumer, volumes of 20, 10 and 5 GiB (deleted before the destroy); in the catalog: the 12 `lake` rows of the deleted sample lake removed and the sample lake rebuilt; in the lake bucket: the fourth catalog dump | clean before the apply and after the destroy | none | partly in the December total below, to be completed; estimate about $0.6 for the cluster and the Spot node |
| 2026-12-30 | preparation for session 5 (no cluster) | the 7 collection lists (93,651,830 bytes) in the landing bucket, downloaded back and sha256-checked; Spark image `b292b4a` | clean before the apply | 1 build, 1 min 27 s | about $0.01 (the download) |
| 2026-12-30 | session 5: 10:33 to 12:15 UTC, about 1.69 cluster-hours, Spot about 1.4 h, node plan `full`; stopped at the image statistics by the 25 % rule | cluster root: 4 resources, destroyed at the end; in the cluster: Spark Operator, MinIO, catalog-db on `dp-catalog`, Valkey, volumes of 20 and 5 GiB (deleted before the destroy); in the catalog: `lakegcs.bronze.source_images` and the multi-source silver tables (581,002 images); in the lake bucket: the fifth catalog dump. About 122,000 image reads (Class B) for statistics that were not kept | clean before the apply and after the destroy | 2 builds in the session (`spark` `8e81340`, 1 min 36 s; `3d12719`, 1 min 31 s) | estimate about $0.8: cluster $0.68, Spot $0.08, reads $0.05, downloads $0.01; Billing to be read later |
| 2026-12-30 | preparation for session 6 (no cluster) | a listing of the 581,002 image objects with their sizes (847 s) and a download of 2,000 of them, 1,562,446,526 bytes (731 s), for the benchmark; Spark image `0c28432` | clean before the apply | 1 build, 1 min 53 s | about $0.19 (the download) |
| 2026-12-30 | session 6: 19:27 to 21:14 UTC, about 1.76 cluster-hours, Spot about 1.4 h, node plan `full`; stopped at the image hashes when an executor ran out of memory | cluster root: 4 resources, destroyed at the end; in the cluster: Spark Operator, MinIO, catalog-db on `dp-catalog`, Valkey (volumes deleted before the destroy); in the catalog: `lakegcs.silver.source_image_hashes` with 499,304 rows (55 of 64 chunks; the log showed 54, see session 7); in the lake bucket: the sixth catalog dump. About 500,000 image reads (Class B) | clean before the apply and after the destroy | none in the session | estimate about $1.0: cluster $0.70, Spot $0.08, reads $0.20; Billing to be read later |
| 2026-12-31 | preparation for session 7 (no cluster) | Spark image `7b7e3a0` (a cap of 1.5 GiB of image bytes per hash worker; the image list computed again from pinned snapshots, without a local checkpoint) | clean before the apply | 1 build, 2 min 11 s | in the December total |
| 2026-12-31 | session 7: 07:25 to 08:11 UTC, about 0.75 cluster-hours, Spot about 0.6 h, node plan `full`; the hashes completed, then dedup was stopped by its no-progress watchdog | cluster root: 4 resources, destroyed at the end; in the cluster: Spark Operator, MinIO, catalog-db on `dp-catalog`, Valkey (volumes deleted before the destroy); in the catalog: `lakegcs.silver.source_image_hashes` with all 581,002 rows; in the lake bucket: the seventh catalog dump. 81,698 image reads (Class B); after the session, the hashes and image table files (about 105 MB) read once for an offline check | clean before the apply and after the destroy | none in the session | estimate about $0.38: cluster $0.30, Spot $0.04, reads $0.03, the offline read about $0.01; Billing to be read later |
| 2026-12-31 | preparation for session 8 (no cluster) | a download of 100 MILK10k archive objects (3,469,311 bytes) to compare with the MILK10k folder, and of 500 full-set images (75,656,751 bytes) for the statistics benchmark ([gke-runbook.md](gke-runbook.md#plan-for-session-8)) | clean before the apply | none yet | about $0.01 (the downloads) |
| 2026-12-31 | session 8: 10:23 to 13:20 UTC, about 2.95 cluster-hours, Spot about 2.77 h, node plan `full`; dedup, sample, gold and the export completed, the statistics stopped at their limit after 38 of 64 chunks | cluster root: 4 resources, destroyed at the end; in the cluster: Spark Operator, MinIO, catalog-db on `dp-catalog`, Valkey (volumes deleted before the destroy); in the catalog: `lakegcs.silver.source_duplicates` (299,811 pairs), `lakegcs.silver.source_image_stats` (344,723 rows), the three `lakegcs.gold.source_*` tables; in the lake bucket: `exports/gold/gold-935e104fdb37/` (8 objects) | clean before and after | 1 build, 2 min 6 s | about $1.50 |
| 2027-01-01 | session 9: 07:34 to 09:48 UTC, about 2.23 cluster-hours, Spot about 2.1 h, node plan `full`; the 26 statistics chunks left, a second apply that wrote nothing, gold and a new export completed | cluster root: 4 resources, destroyed at the end; in the cluster: Spark Operator, MinIO, catalog-db on `dp-catalog`, Valkey (volumes deleted before the destroy); in the catalog: `lakegcs.silver.source_image_stats` with all 581,002 rows, the gold tables with new versions; in the lake bucket: `exports/gold/gold-0a99197370d9/` (8 objects), the earlier export kept. 472,558 image reads (Class B) | clean before and after | 1 build, 1 min 31 s | about $1.22 |
| 2027-01-01 | session 10: 10:39 to 11:10 UTC, about 0.51 cluster-hours, Spot about 0.4 h, node plan `full`; gold with every silver pair and a new export completed | cluster root: 4 resources, destroyed at the end; in the cluster: Spark Operator, MinIO, catalog-db on `dp-catalog`, Valkey (volumes deleted before the destroy); in the catalog: `lakegcs.gold.build_entities` (new) and 1,540 new pair versions; in the lake bucket: `exports/gold/gold-cc6dd6abf21a/` (8 objects), the earlier exports kept | clean before and after | 1 build, 2 min 13 s | about $0.23 |

**Billing actuals so far.** Billing does not split the cost by session, so the rows are compared by day and in total (Reports, this project, gross cost, no savings; ₫25,850 to the dollar).

| Period | Billing | Estimate in the rows | Note |
|---|---:|---:|---|
| 2026-12-25 (base, images, transfer, session 1, the stopped session 2) | ₫5,755, about USD 0.22 | about $0.2 for session 1 | read earlier; Compute Engine ₫2,498, Kubernetes Engine ₫1,858, Cloud Storage ₫1,249, Networking ₫150 |
| December so far (2026-12-25 to part of 2026-12-29) | ₫241,572, about USD 9.35 | about $8.8 for the sessions up to 2026-12-28, about $1.8 more for sessions 3b, 4a and 4b | Cloud Storage ₫166,076 (about $6.42), Compute Engine ₫54,688 ($2.12), Kubernetes Engine ₫19,004 ($0.74), Networking ₫1,804 ($0.07), Artifact Registry ₫0 |

The bar for 2026-12-28 is mostly Cloud Storage: the Class A operations of session 3 (estimated at about $6.1, plus $0.4 of Class B). The total also holds the storage kept between sessions. 2026-12-29 (sessions 3b, 4a and 4b) is only partly in; its share is completed from Billing later.

## Session details

### Base root

26 resources from `deploy/terraform/base`, the plan checked against the expected list before the apply:

| Type | Count | What |
|---|---:|---|
| `google_project_service` | 11 | the APIs of the plan |
| `google_artifact_registry_repository` | 1 | `milk10k-data`, Docker, `us-central1`, immutable tags |
| `google_storage_bucket` | 2 | `<project>-dp-landing`, `<project>-dp-lake`: private, no soft delete |
| `google_compute_disk` | 1 | `dp-catalog`, 10 GB `pd-standard`, `us-central1-a` |
| `google_service_account` | 3 | `dp-nodes`, `dp-lake-jobs`, `dp-cloud-build`; no user-managed keys (checked) |
| IAM bindings | 8 | the roles of runbook step 8 |

Then the transfer agent's roles on the landing bucket were changed to the documented sink roles: `roles/storage.legacyBucketWriter` and `roles/storage.objectViewer` added, `roles/storage.objectAdmin` removed (a plan of exactly 2 to add, 1 to destroy).

The leftover check also listed six enabled APIs outside the plan. The project's audit log shows that Google enabled them as dependents: `apptopology`, `bigquerydatatransfer` and `telemetry` with the default APIs of a new project, `backupdr` and `servicenetworking` with `compute`, and `file` with `container`. The check now expects them. No resource of theirs exists.

### Images

| Image | Tag | Build | Size in the registry |
|---|---|---:|---:|
| Spark runtime | `spark:4.1.4-iceberg1.12.0-py3.12-f1b62b8` | 136 s | 1.089 GB |
| Flink | `flink:2.3.1-py3.12-f1b62b8` | 159 s | 0.641 GB |
| Feast | `feast:0.69.0-py3.12-f1b62b8` | 119 s | 0.913 GB |
| Airflow (`kubernetes` target) | `airflow:3.4.1-py3.12-b5d4ce8` | 47 s | 0.327 GB |
| Spark runtime (full-set jobs) | `spark:4.1.4-iceberg1.12.0-py3.12-38f5fcb` | 89 s | 1.089 GB |
| Feast (with `lake_session.py`) | `feast:0.69.0-py3.12-38f5fcb` | 136 s | 0.913 GB |

The Airflow image failed twice with the classic build step (31 s and 37 s): the build host's Docker daemon could not unpack a layer of the pinned base. It was built with buildx and a BuildKit container instead, from the same base digest ([gke-runbook.md](gke-runbook.md) step 9). Its tag carries a later commit, because the build config changed.

Registry storage: about 2.97 GB (2.77 GiB), so about $0.23 a month for the part above the free 0.5 GiB, at the rate in the runbook.

After the session 3 builds the repository holds 4,219.6 MB (as `gcloud artifacts repositories describe` prints it), about $0.37 a month above the free 0.5 GiB [verify: the unit of that figure]. The later rows of the table are rebuilds; the earlier tags stay (tags are immutable).

### Snapshot transfer

- **Job:** `isic-snapshot`, one-time, HTTP URL list read from a private `gs://` path in the landing bucket through the Storage Transfer API. The list has no MD5 column; STS accepted it.
- **Source state:** a manifest of the HEAD values of both files is kept outside the repository (data plan §4).
- **Result:** SUCCESS in 65 min, 114,085,872,822 bytes at 29.2 MB/s on average, 2 of 2 objects, 0 failures. Both sizes equal the manifest, and the parquet's MD5 equals its source ETag. The per-member CRC-32 check of the zip runs later, in the unpack job.
- **Objects:** they land under `isic-archive.s3.amazonaws.com/snapshots/` in the landing bucket.
- **Storage:** 114 GB in GCS Standard costs about $2.3 a month (data plan §4, an estimate).

Nothing in this session ran on a VM, and no cluster existed.

### Session 1: first cluster

- **Pre-flight:** the four checks of runbook step 12 passed; `admin_cidrs` had to be refreshed (the address had changed); the leftover check was clean.
- **Cluster root:** 4 to add (the cluster, pools `core` and `batch`, the Workload Identity binding of `lake-jobs`), 0 to change or destroy. Zonal in `us-central1-a`, REGULAR channel, GKE 1.36.6-gke.1146000. `core`: 2 × `e2-standard-4` on demand; `batch`: 0 to 1 × `e2-standard-4` Spot, tainted. Boot disks 50 GB `pd-balanced`. `max_surge` 0, `max_unavailable` 1; maintenance exclusion `session` with scope `NO_MINOR_OR_NODE_UPGRADES`. This version deprecates `remove_default_node_pool`, so the cluster is now made with `initial_node_count = 0` and no default pool. Apply 6 min 26 s, destroy 9 min 38 s.
- **Spark Operator 2.6.1:** installed in 57 s. `spark-version-check` (the PySpark pi example of our runtime image) reached COMPLETED in about 2 min 20 s, including the scale-up of the Spot node. The operator submits with its bundled client, Spark 4.2.1; the driver log says `Running Spark version 4.1.4`. Driver on `core`, both executors on `batch`. No fallback was needed.
- **Airflow chart 1.22.0:** installed in 1 min 49 s with our image and `airflowVersion` 3.4.1. The migration job completed, every pod was Ready with 0 restarts, `airflow version` in the scheduler printed 3.4.1, and `lake_batch` parsed with `DP_RUNNER=kubernetes` (11 tasks, no import errors). The chart's default log volumes (100 Gi each for the scheduler and the triggerer) are turned off in the values. No fallback was needed.
- **MinIO:** the pinned Chainguard digest pulled directly from `cgr.dev`. Server and init job were ready in 41 s; buckets `raw` and `lakehouse`, the policy and the user `lake` were made by the same `minio/init.sh` as in Compose. A job in namespace `batch` listed both buckets, wrote, listed and removed an object as user `lake`.
- **Landing bucket in the cluster:** a pod acting as `dp-lake-jobs` through Workload Identity mounted the snapshot prefix read-only with the Cloud Storage FUSE CSI driver and listed both objects at their manifest sizes; a write was refused.
- **Not done in this session:** `silver-sample` with its output table, and `lake_batch` with `feast_materialize` on GKE. They need the catalog database on `dp-catalog`, `clinic-db`, Valkey, the Feast registry, the sample package in the landing bucket and the task-pod volumes of the Kubernetes runner, none of which is built yet. The budget was checked in the Console, not from the command line: listing budgets needs an API outside the plan (see Budget above).

### Preparation for session 2 (no cluster)

- **Sample package:** `gcloud storage rsync` of the local package without the zip into `sample/isic2018_task3_train/` of the landing bucket: 10,018 objects, 2,774,931,299 bytes (10,015 images and the three sidecar files), equal to the local files. 14 min at about 3.3 MB/s from the laptop. Storage about $0.06 a month.
- **Airflow image:** rebuilt with Cloud Build because the DAGs are baked in and the Kubernetes runner changed: `airflow:3.4.1-py3.12-6954a79`, SUCCESS in 36 s. The earlier tag stays (tags are immutable).

### Preparation for session 3 (no cluster)

- **Images:** Spark and Feast rebuilt with Cloud Build at one commit: `spark:4.1.4-iceberg1.12.0-py3.12-38f5fcb` (the unpack job, `bronze_full.py`, `catalog_session.py`, `silver.py --full`), SUCCESS in 1 min 29 s, and `feast:0.69.0-py3.12-38f5fcb`, SUCCESS in 2 min 16 s. The Feast image copies `lake_session.py` again, which `push_table.py` imports; the slimmed `f1b62b8` image had left it out. Session 2 worked around that with ConfigMap `spark-helpers`, which is now removed. Every manifest pins the two new tags.
- **Local tests of the same code:** listed under runbook step 14, "Before the session".

### Session 2, first attempt: stopped after the apply

- **Pre-flight:** the four checks passed, `admin_cidrs` unchanged, leftover check clean.
- **Cluster root:** plan 4 to add, 0 to change or destroy, no warning; apply 4 added in 6 min 33 s; two `core` nodes Ready on GKE 1.36.6-gke.1146000.
- **Stopped:** the session was ended right after the apply, before any workload was deployed. No volume, Helm release or namespace of ours was created, so there was no catalog database to dump and no volume to delete. Destroy 4 destroyed in 9 min 28 s; leftover check clean; kubeconfig deleted.
- **Moves to the next session:** all of runbook step 13 from step 3 on: `silver-sample` with its output tables, the `lake_batch` run with `feast_materialize`, the first catalog dump, and the three screenshots.

### Session 2

- **Pre-flight:** the four checks passed, `admin_cidrs` unchanged, leftover check clean. The sample package (2,774,931,299 bytes) and the three image tags were in place.
- **Cluster root:** plan 4 to add, 0 to change or destroy, no warning; apply 6 min 34 s; destroy 9 min 38 s.
- **Lake services:** MinIO, catalog-db and Valkey Ready in 48 s. The catalog database's PersistentVolume bound the kept `dp-catalog` disk, which was empty, so the init scripts made `iceberg_catalog` and `feast_registry` on it. `minio-init`, clinic-db, the Spark Operator, the `batch` objects and the FUSE check took under a minute each.
- **Clinic seed and sample load:** the seed wrote 4,986 patients, 7,470 lesions, 8,128 visits and 9,812 observations. `sample-load` read the package through FUSE and uploaded 10,018 objects (2,774,931,299 bytes, 0 failed) to MinIO, then wrote bronze: `isic_image_objects` and `isic_metadata`, 10,015 rows each. It took 4 min 11 s, against 15-25 min expected.
- **silver-sample:** the first run failed at its first SQL statement, because a cluster-mode driver does not read the image's `spark-defaults.conf` ([gke-runbook.md](gke-runbook.md#what-session-2-changed)). With the lake settings in `sparkConf`, the second run reached COMPLETED in 2 min 40 s. The driver ran on `core`, both executors on the Spot node. Output: `silver.isic_images` 10,013 rows, `isic_image_duplicates` 2, `clinic_observations` 9,812, `image_clinical` 10,013, the same as locally; `table-counts` exited 0.
- **Feast:** `feast apply` failed twice before it worked: the Feast image lacked the Spark jobs' `lake_session`, and gold did not exist yet. After the ConfigMap `spark-helpers` and the new `gold-sample` job (`image_features` 10,013 rows, `lesion_features` 7,470, `patient_features` 4,952, `image_labels` 10,013), it registered the 4 feature views in 1 min 6 s.
- **Airflow:** the first install timed out after 15 min because the API server could not open its passwords file on a read-only Secret mount. With the file copied into an `emptyDir`, `helm upgrade` finished in 1 min 9 s.
- **lake_batch on GKE:** the run of the last daily interval succeeded in 11 min 6 s. 8 tasks ran as pods in `batch` through the Kubernetes runner, `choose_gate_input` ran in the scheduler, and `prepare_faults` and `drop_faults` were skipped. The data-quality gate passed 43 of 43 expectations in 4 suites, and `feast_materialize` succeeded. Reports went to the lake bucket's `reports/` prefix.
- **Catalog dump:** 21 s; `globals.sql`, `iceberg_catalog.dump` and `feast_registry.dump` under `backups/catalog/` in the lake bucket, 31,230 bytes in total.
- **Teardown:** both Helm releases uninstalled, the workloads and the 4 volume claims deleted; `dp-catalog` Released (Retain) and not attached, no `pvc-` disk left. Leftover check clean; kubeconfig deleted.
- **Not done:** nothing of the session plan is left over. The full set (session 3) and the stream (session 4) are next.

| What it shows | File |
|---|---|
| Airflow UI: the `lake_batch` run graph on GKE, every task green, the two fault tasks skipped | [gke-airflow-dag-run.png](images/gke-airflow-dag-run.png) |
| Terminal: `silver-sample` COMPLETED and the output of `table-counts` | [gke-spark-silver.png](images/gke-spark-silver.png) |
| Terminal: the pods of MinIO, catalog-db, Valkey, the Spark Operator, Airflow and clinic-db, all Running | [gke-pods.png](images/gke-pods.png) |

### Session 3

- **Pre-flight:** the four checks passed, `admin_cidrs` unchanged, leftover check clean; the zip (114,077,787,431 bytes) and the metadata Parquet (8,085,391 bytes) in the landing bucket.
- **Cluster root:** plan 4 to add, 0 to change or destroy; apply 7 min 8 s. Steps 1-11 ended 12 min 27 s after the apply started, as in session 2.
- **Unpack:** the first pod wrote 427 objects a minute because its 32 threads shared one file handle on the zip, which Cloud Storage FUSE serves one read at a time. The fix (one handle per thread, one ranged read per small member) was tested on the sample zip and built into `spark:…-c1deaa1`. The restarted Job then ran 64 threads at 1.37 GB and 7,018 objects a minute of batch time. One pod stalled after 28 batches with every thread waiting on FUSE; deleting it let the next pod resume from the markers. The last of the 291 batches finished 1 h 40 min after the Job started. All 581,007 members passed their size and CRC-32 check, and no batch failed.
- **Unpack check:** the in-pod check read one object size at a time through FUSE and had not finished 2 h 18 min after the apply, so the Job was stopped under the 2 h rule and `summary.json` was not written. A check from the laptop compared the 291 member lists with `plan.json` (the central directory's totals) and with a listing of the bucket. It found 581,007 objects with exactly the listed keys and sizes, 113,999,998,423 bytes, no duplicate keys and no object outside the lists, plus 3 empty folder objects. The per-type counts equal [data-plan.md](data-plan.md) §2.1: 580,766 JPEG, 82 TIFF and 154 PNG files, and 5 other files. The in-pod check is run again first in the next session, with its sizes read in parallel.
- **Not done:** `full-bronze` and `full-silver` did not run (the stop rule came first); the zip is not deleted.
- **Lake size:** `make gke-lake-size` from the laptop after the teardown (602 s): `raw/` 113,999,998,423 bytes = 114.00 GB = 106.17 GiB, `warehouse/` 0 bytes (no full-set table yet), so the counted total is 114.00 GB, at least 100 GB. Listed, not counted: `unpack-state/` 135,704,185 bytes, `backups/` 62,460, `reports/` 4,415,225. A first run stopped with exit 2 because gcloud exits 1 on an empty prefix (`warehouse/`); an empty prefix now counts as 0 bytes.
- **Catalog dump:** 28 s; three files under `backups/catalog/`.
- **Teardown:** the Spark Operator uninstalled, the workloads and the 3 volume claims deleted; `dp-catalog` Released and not attached, no `pvc-` disk. `terraform destroy` was cut off twice by restarts of the tool that ran it, while Google's delete operation went on; once that operation was done, a third run found nothing left (0 destroyed, empty state). The Workload Identity binding is gone, the leftover check is clean, and the kubeconfig is deleted.

### Session 3b

- **Preparation (no cluster):** the unpack job got `--stall-seconds 180` and the full-set Spark drivers `DP_WATCHDOG_SECONDS=180` (`spark/jobs/watchdog.py`): both exit with code 4 after 3 min without progress. The lake bucket is mounted without `implicit-dirs`; every folder the job uses already exists as an object. `full-bronze` spreads the metadata over 24 partitions. Tested locally on the batch profile (bronze 10,015 + 10,015 rows, silver 10,013 images, the watchdog silent), then built as `spark:…-d14950e`.
- **Pre-flight and cluster root:** the four checks passed, `admin_cidrs` unchanged, leftover check clean; plan 4 to add, apply 6 min 27 s. Steps 2-11 took 6 min; the seed wrote 4,986 patients, 7,470 lesions, 8,128 visits and 9,812 observations.
- **Unpack check:** every batch had a marker, so the job went straight to the check. Reading the 581,002 sizes through FUSE ran at about 100 requests a second with 64 threads and would have ended after the time box. The check now lists names and sizes from the bucket's JSON API, 1,000 objects per request, with the pod's own Workload Identity token. That change was built in the session (`spark:…-91e6a1d`, 1 min 25 s). The new check passed in 1 min 46 s: 581,007 members and 113,999,998,423 bytes checked against the central directory with 0 mismatches, 291 batches marked, 581,002 image objects (113,871,989,515 bytes) with none missing and none outside the index. `summary.json` is in the lake bucket.
- **Full-set bronze:** COMPLETED in 8.2 min. `bronze.isic_image_objects` and `bronze.isic_metadata` have 581,002 rows each, with 0 duplicate ids, 0 images without metadata and 0 metadata rows without an image.
- **Full-set silver:** the first run failed after 9 min: an executor was OOM-killed (exit 137) in the last MERGE, and the local checkpoint blocks it held were lost. The executors were resized to 2.5 GiB + 1.5 GiB overhead (the overhead holds the Python workers), with 48 shuffle partitions. The retry COMPLETED in 10.6 min. `silver.isic_images` 581,002 rows, `silver.isic_image_duplicates` 0, `silver.clinic_observations` 9,812, `silver.image_clinical` 581,002, of which 9,812 have a clinic observation. 501,777 images have a diagnosis that the silver mapping leaves unmapped (counted, not dropped). The four tables written by the first run came back unchanged.
- **Lake size:** `make gke-lake-size` from the laptop (10 min 32 s): `raw/` 113,999,998,423 bytes, `warehouse/` 164,232,907 bytes, total 114,164,231,330 bytes = 114.16 GB = 106.32 GiB, at least 100 GB.
- **Catalog dump and teardown:** dump 28 s (three files); the Spark Operator uninstalled, the workloads and 3 volume claims deleted, `dp-catalog` Released, no `pvc-` disk. `terraform destroy` ran detached: 4 destroyed in 9 min 30 s, at 08:40 UTC, inside the 2 h box. The Workload Identity binding is gone, the leftover check is clean, the kubeconfig is deleted. The zip was then deleted.

| What it shows | File |
|---|---|
| Terminal: the in-pod unpack check after session 3b: 581,007 members and 113,999,998,423 bytes checked, 0 mismatches, 581,002 image objects | [gke-unpack-check.png](images/gke-unpack-check.png) |
| Terminal: `kubectl get sparkapplication -n batch` with `full-bronze` and `full-silver` COMPLETED, their row counts and durations | [gke-spark-full.png](images/gke-spark-full.png) |
| Terminal: `make gke-lake-size` after session 3b: `raw/` 113,999,998,423 bytes plus `warehouse/` 164,232,907 bytes, total 114,164,231,330 bytes = 114.16 GB = 106.32 GiB | [gke-lake-size.png](images/gke-lake-size.png) |

### Session 4a

- **Scope:** Kafka (KRaft, one node), Apicurio and both Flink jobs on GKE, with checkpoints in MinIO. The source is the fixed event list of the local replay test, written into the two CDC topics. clinic-db, Debezium, the writer, the sample lake and Feast are left for session 4b.
- **Pre-flight and cluster root:** the checks passed, `admin_cidrs` unchanged, leftover check clean; plan 4 to add, apply 8 min 0 s.
- **Services:** 15 Secrets and 12 ConfigMaps; MinIO with its buckets in 41 s; Kafka and Apicurio Ready in 1 min 3 s; 5 topics and the BACKWARD rule in 43 s. Apicurio exited once at start because Kafka's name did not resolve yet, then started cleanly.
- **Replay:** 12 events to `cdc.clinic.lesion_observations` and 9 to `cdc.clinic.visits` (3 partitions each) in 1 min 15 s.
- **Flink:** the operator chart deployed in 46 s. Both FlinkDeployments reached RUNNING / STABLE 2 min 47 s after the apply, with 0 restarts. Each job checkpoints every 10 s to `s3://lakehouse/flink/<job>/`: the first 23 and 20 checkpoints took a median of 170 and 226 ms. 88 and 85 had completed when the screenshot was taken.
- **Window output:** `stream-check` read 7 records from `stream.lesion-activity` and 6 from `stream.patient-visits`, each with `window_start` and `window_end` 5 min apart.
- **Lag:** the groups `flink-lesion-activity` and `flink-patient-visits` had read 12 of 12 and 9 of 9 records, with lag 0 on all 6 partitions.
- **Teardown:** started 35 min after the apply. The FlinkDeployments were deleted before the operator, then the workloads and 2 volume claims; no `pvc-` disk was left. `terraform destroy` ran detached: 4 destroyed in 9 min 51 s, at 10:42 UTC. The leftover check is clean and the kubeconfig is deleted.

| What it shows | File |
|---|---|
| Terminal: `show_stream.py flink`: both FlinkDeployments RUNNING / STABLE, their JobManager and TaskManager pods, 88 and 85 checkpoints completed | [gke-flink-running.png](images/gke-flink-running.png) |
| Terminal: `show_stream.py windows`: the last 5 window records of `stream.lesion-activity` and `stream.patient-visits` with `window_start` and `window_end` | [gke-window-output.png](images/gke-window-output.png) |
| Terminal: `show_stream.py lag`: 10 topics with partitions and retention; both Flink groups with lag 0 | [gke-kafka-lag.png](images/gke-kafka-lag.png) |

### Session 4b

- **Scope:** change data capture from clinic-db through Debezium into both Flink jobs, and the first GKE run of the Feast image `38f5fcb` on a rebuilt sample lake.
- **Pre-flight and cluster root:** the checks passed, `admin_cidrs` unchanged, leftover check clean; plan 4 to add, apply 6 min 29 s. Steps 2-11 took 10 min, 5 of them lost because `minio-init` was applied late. The seed wrote 4,986 patients, 7,470 lesions, 8,128 visits and 9,812 observations.
- **Catalog reset:** the list-only job showed the 12 tables of catalog `lake` (bronze 2, silver 5, gold 4, stream 1), all in MinIO, and their 8 namespace rows as `remove`, and the 6 `lakegcs` tables as `keep`. The reset deleted 12 tables and 8 namespace rows; `lakegcs` kept its 6 tables.
- **Sample lake:** `sample-load` 4 min 9 s (10,018 objects, bronze 10,015 + 10,015 rows), `silver-sample` 3 min 34 s (10,013 rows), `gold-sample` 6 min 35 s (`lesion_features` 7,470, `patient_features` 4,952, `image_labels` 10,013 rows).
- **Feast:** `feast-apply` completed in 2 min 17 s: the push table `lake.stream.lesion_activity` exists and the 4 feature views are deployed.
- **CDC:** Kafka was Ready before the registry and Connect started; neither restarted. Connect's pinned digest no longer existed on quay.io (the tag `3.7.1.Final` had been pushed again that day), so the manifests now pin the new digest of the same tag. The connector registered with HTTP 201, and connector and task were RUNNING. Connect created the two CDC topics on the writer's first changes.
- **Flink:** both FlinkDeployments RUNNING / STABLE 3 min 21 s after the apply, 0 restarts; 44 and 41 checkpoints by the evidence step, median 173 and 204 ms.
- **Change events and windows:** `cdc-check` read 358 change events on `cdc.clinic.lesion_observations` and 385 on `cdc.clinic.visits`. `stream-check` read 240 records on `stream.lesion-activity` and 252 on `stream.patient-visits`, for the window 15:10-15:15 UTC, the first full window after the writer started.
- **Freshen:** the consumer pushed 240 windows (the backlog) in 3.60 s, then one batch per window: 296, 293 and 293 windows in 0.41-0.45 s, 61-77 s after the window end (the 1 min watermark plus up to 17 s). 1,122 windows in total; lag of `feast-freshen` 0 on its 3 partitions.
- **Teardown:** started 1 h 15 min after the apply. Writer, freshen, both FlinkDeployments and both operators removed; dump 28 s (three files); workloads and 4 volume claims deleted, `dp-catalog` Released, no `pvc-` disk. `terraform destroy` ran detached: 4 destroyed in 9 min 33 s, at 15:48 UTC. The leftover check is clean and the kubeconfig is deleted.

| What it shows | File |
|---|---|
| Terminal: `show_stream.py cdc`: the last change events of both CDC topics (operation, ids, event time, source time) and the window records they produced | [gke-cdc-events.png](images/gke-cdc-events.png) |
| Terminal: `show_stream.py feast`: `feast-apply` with the push table and the 4 feature views, the freshen consumer's 4 pushes, and the lag of `feast-freshen` | [gke-feast-freshen.png](images/gke-feast-freshen.png) |

### Session 5

- **Scope:** the multi-source jobs on the full set (runbook step 15c): adapters, the taxonomy gate, the GX checks, image statistics for every image, dedup, a near-duplicate sample and gold.
- **Before the cluster:** the six lists and their metadata uploaded in 27 s, downloaded back in 17 s; all 7 sha256 equal. Spark image `b292b4a` built in 1 min 27 s; offline checks passed.
- **Pre-flight and cluster root:** the checks passed, `admin_cidrs` unchanged, leftover check clean; plan 4 to add, apply 6 min 24 s. Steps 2-10 took 3 min 22 s.
- **Bronze, silver, GX:** `sources-bronze` 10 min 54 s: 581,002 rows, 581,002 distinct ids, every per-source count equal to the local run. `sources-silver` 7 min 0 s: gate passed, counts equal to the local run (the MILK10k label agreement needs the local folder and is not measured on GKE). `sources-gx` 2 min 23 s: 24 expectations, 0 failed, `expected_images` 581,002.
- **Image statistics:** failed twice (a module shipped twice, then a scan of 301,989,888 pixels above Pillow's limit), each fixed (the second with image `3d12719`). The third attempt read about 114,000 images in 42.8 min (44.5 images/s on 3 executor cores) and was stopped at 44 min by the 25 % rule; the job writes at its end, so no statistics were kept. Dedup, the near-duplicate sample and gold did not run.
- **Teardown:** 1 h 30 min after the apply. Catalog dump 19 s (three files); workloads and 2 volume claims deleted, `dp-catalog` Released, no `pvc-` disk. `terraform destroy`: 4 destroyed in 9 min 28 s, at 12:14:50 UTC. The leftover check is clean and the kubeconfig is deleted.

| Step | Time | Cost estimate |
|---|---:|---:|
| pre-flight, lists check, image build (no cluster) | about 5 min | about $0.01 |
| cluster apply | 6 min 24 s | $0.04 |
| steps 2-10 | 3 min 22 s | $0.02 |
| `sources-bronze` | 10 min 54 s | $0.08 |
| `sources-silver` | 7 min 0 s | $0.05 |
| `sources-gx` | 2 min 23 s | $0.02 |
| image statistics, three attempts and two rebuilds | 55 min 52 s | $0.43 plus $0.05 of reads |
| teardown and destroy | 10 min 56 s | $0.08 |
| idle between steps | about 4 min | $0.03 |
| total | about 1.69 cluster-hours | about $0.8 |

The estimates use $0.40 per cluster-hour and $0.06 per Spot hour (runbook step 15c, Cost); Billing is read later.

### Session 6

- **Scope:** the image hashes on the full set, then dedup, the near-duplicate sample and gold (runbook step 15c, *Plan for the next run*). Bronze, silver and GX were kept in the catalog from session 5.
- **Before the cluster:** Spark image `0c28432` built in 1 min 53 s, with the hashes job; offline checks passed; the pre-flight and leftover check were clean.
- **Cluster root and placement:** plan 4 to add, apply 6 min 32 s; steps 2-10 3 min 25 s. On the core nodes 1.57 vCPU and 3.11 GiB of 7.84 vCPU and 26.65 GiB were requested, so the driver and 3 executors left 2.27 vCPU and 9.17 GiB free: 3 executors ran on `core` and 3 on the Spot node.
- **Image hashes:** the first attempt failed at the start (an executor pod template without a container list). The second ran 4 chunks at 63.3 ms per image and core and was stopped to raise the reads in flight from 8 to 32. The third ran 50 chunks at 54.8 ms per image and core, then one executor was `OOMKilled` at its 4 GiB limit; the job's local checkpoint went with it and the job failed. 55 of 64 chunks were kept: 499,304 of 581,002 images. The log showed 54 chunk lines: chunk 54 was committed, and the row count that runs after the commit hit the lost blocks (found in session 7). Dedup, the sample and gold did not run.
- **Teardown:** started at once, 1 h 35 min after the apply. Catalog dump 18 s (three files); workloads and volume claims deleted, `dp-catalog` Released, no `pvc-` disk. `terraform destroy`: 4 destroyed at 21:13:27 UTC. The leftover check is clean and the kubeconfig is deleted.

| Step | Time | Cost estimate |
|---|---:|---:|
| pre-flight, image build (no cluster) | about 5 min | free tier |
| cluster apply | 6 min 32 s | $0.04 |
| steps 2-10 and the core reading | 3 min 56 s | $0.03 |
| image hashes, three attempts | 1 h 23 min 58 s | $0.56 plus $0.08 Spot and $0.20 of reads |
| teardown and destroy | 10 min 58 s | $0.07 |
| total | about 1.76 cluster-hours | about $1.0 |

The estimates use $0.40 per cluster-hour and $0.06 per Spot hour (runbook step 15c, Cost); Billing is read later.

### Session 7

- **Scope:** the image hashes left from session 6, a second apply that must write nothing, then dedup, the near-duplicate sample and gold (runbook step 15c, *Plan for session 7*).
- **Before the cluster:** Spark image `7b7e3a0` built in 2 min 11 s; offline checks passed; the pre-flight and leftover check were clean.
- **Cluster root and placement:** plan 4 to add, apply 6 min 2 s; steps 2-10 3 min 4 s. The core nodes had the same free room as in session 6 (2.27 vCPU and 9.17 GiB after the driver and 3 executors), so 3 executors ran on `core` and 3 on the Spot node.
- **Image hashes:** 9 chunks, 81,698 images, in 16 min 29 s from the apply of the app (822 s of chunk work), at about 60 ms per image and core. No executor was lost. The table holds 581,002 rows, all at hash version 3, and no chunk is left. The second apply read no image and wrote nothing (1 min 55 s).
- **Dedup:** the blocking finished (115,387,740 band comparisons, 1,691,860 pairs within 3 bits, 27 buckets of more than 2,000 images skipped). No Spark task finished in the next 180 s, and the job's no-progress watchdog stopped it after 5 min 5 s. Why the write stage stalled is not known (runbook step 15c, *What session 7 changed*). The sample and gold did not run, and no further session is planned: they are listed in [postponed.md](postponed.md).
- **Teardown:** started at once, 34 min after the apply. Catalog dump 21 s; workloads and volume claims deleted. `terraform destroy`: 4 destroyed at 08:10:16 UTC, 9 min 58 s. The leftover check is clean and the kubeconfig is deleted.

| Step | Time | Cost estimate |
|---|---:|---:|
| pre-flight, image build (no cluster) | about 6 min | free tier |
| cluster apply | 6 min 2 s | $0.04 |
| steps 2-10 and the core reading | 3 min 37 s | $0.02 |
| image hashes and the second apply | 18 min 33 s | $0.12 plus $0.03 Spot and $0.03 of reads |
| dedup, stopped | 5 min 17 s | $0.04 plus $0.01 Spot |
| teardown and destroy | 11 min 14 s | $0.08 |
| offline read of the table files (no cluster) | about 1 min | about $0.01 |
| total | about 0.75 cluster-hours | about $0.38 |

The estimates use $0.40 per cluster-hour and $0.06 per Spot hour (runbook step 15c, Cost); Billing is read later.

### Session 8

- **Scope:** dedup within 1 bit, the 30-pair sample, the image statistics, gold and its export on the full set (runbook step 15c, *Plan for session 8*).
- **Before the cluster:** the two ISIC 2018 lists in the landing bucket (sha256 equal after a download); Spark image `2d4abc0` built in 2 min 6 s; offline checks passed; the pre-flight and leftover check were clean.
- **Memory:** the dedup driver had 4 GiB plus 1 GiB overhead, and its one executor 3 cores and 6 GiB plus 2 GiB overhead, at least the passing local run (one JVM of 4 GiB with 3 task slots). The statistics had 6 executors of 1 core and 2.5 GiB plus 1.5 GiB, the export driver 3 GiB plus 2 GiB.
- **Dedup and sample:** 299,811 pairs within 1 bit, equal to the offline search per source pair; the sample of 30 cross-source pairs is outside the repo, with its key in a separate file; it was labelled after the session ([multi-source.md](multi-source.md#dedup)).
- **Statistics:** 38 of 64 chunks (344,723 images) before the 2 h 18 min limit, at 142.7 ms per image and core against 67.5 planned (runbook, *What session 8 changed*).
- **Gold and export:** gold COMPLETED on the full set; the export `gold-935e104fdb37` was read back with boto3 and pyarrow, every checksum and row count equal to the manifest.
- **Teardown:** catalog dump 25 s; `terraform destroy` 4 destroyed at 13:20:06 UTC, 9 min 30 s; the leftover check is clean and the kubeconfig is deleted.

| Dedup against the offline search | Session times |
|---|---|
| <img src="images/s10-dedup-vs-offline.png" width="220" alt="GKE and offline dedup: 299,811 pairs each over 15 source pairs, no differences"> | <img src="images/s10-session8-times.png" width="220" alt="Session 8 step times from the apply to the leftover check"> |

| Step | Time | Cost estimate |
|---|---:|---:|
| pre-flight, list upload, image build (no cluster) | about 7 min | free tier |
| cluster apply | 6 min 24 s | $0.04 |
| steps 2-10 and the core reading | 4 min 14 s | $0.03 |
| dedup | 5 min 15 s | $0.04 plus $0.01 Spot |
| near-duplicate sample and its copy | 1 min 45 s | $0.01 |
| image statistics, stopped at the limit | 2 h 18 min 29 s | $0.92 plus $0.14 Spot and $0.14 of reads |
| gold | 7 min 55 s | $0.05 plus $0.01 Spot |
| export | 1 min 55 s | $0.01 |
| teardown and destroy | 11 min 25 s | $0.08 plus $0.01 Spot |
| export read back (no cluster) | about 1 min | about $0.01 |
| total | about 2.95 cluster-hours | about $1.50 |

The estimates use $0.40 per cluster-hour, $0.06 per Spot hour and $0.0004 per 1,000 reads; Billing is read later.

### Session 9

- **Scope:** the 26 statistics chunks left, a second apply that must write nothing, gold with every MILK10k pair, and a new export version (runbook, *Plan for session 9*).
- **Before the cluster:** Spark image `59f19db` built in 1 min 31 s (the pair change and the timing line); offline checks passed; the pre-flight and leftover check were clean.
- **Statistics:** the 26 chunks (236,279 images) in 1 h 39 min 25 s, 208-267 s per chunk; `remaining` 0 and 581,002 rows. The second apply wrote nothing: 0 chunks and 0 images computed, in 1 min 55 s.
- **Speed:** each chunk ran 96 tasks over twice its images, 472,558 in all, so every image was read and decoded twice. Per pass, 58.0 ms of compute and 59.0 ms of task wall time per image, near the 67.5 ms planned; the Python worker was busy 0.98 of the time, and CFS throttled 24-28 % of the periods, 1,854 s of 27,891 s of task time (runbook, *What session 9 changed*).
- **Gold and export:** gold COMPLETED in 8 min 39 s and appended 236,279 feature versions and 5,719 pair versions; the export `gold-0a99197370d9` (2 min 18 s) has 581,002 feature rows, 581,002 label rows and 6,292 pair rows (5,719 MILK10k, 573 `isic_other` from session 8). Read back with boto3 and pyarrow: every checksum and row count equal to the manifest. `gold-935e104fdb37` stays in the bucket.
- **Teardown:** catalog dump 24 s; `terraform destroy` 4 destroyed at 09:48:03 UTC, 9 min 38 s; the leftover check is clean and the kubeconfig is deleted.

| Step | Time | Cost estimate |
|---|---:|---:|
| pre-flight, image build, plan (no cluster) | about 5 min | free tier |
| cluster apply | 6 min 4 s | $0.04 |
| steps 2-10 and the supervisor start | 3 min 55 s | $0.03 |
| image statistics, 26 chunks | 1 h 39 min 25 s | $0.66 plus $0.10 Spot and $0.19 of reads |
| second apply, nothing written | 1 min 55 s | $0.01 |
| gold | 8 min 39 s | $0.06 plus $0.01 Spot |
| export | 2 min 18 s | $0.02 |
| teardown and destroy | 11 min 34 s | $0.08 plus $0.01 Spot |
| export read back (no cluster) | about 1 min | about $0.01 |
| total | about 2.23 cluster-hours | about $1.22 |

The estimates use the same rates as session 8; Billing is read later.

### Session 10

- **Scope:** gold with every pair of silver `lesion_image_pairs` and the latest-build export, then a new export version (runbook, *Plan for session 10*). No statistics, hashes or dedup.
- **Before the cluster:** Spark image `a577bb0` built in 2 min 13 s, set in the gold and export manifests only; offline checks passed; the pre-flight and leftover check were clean.
- **Gold:** COMPLETED in 8 min 12 s. Silver and the build both have 5,719 milk10k and 1,540 isic_other pairs; 1,540 pair versions appended (the pair table holds 9,860 rows with its history), features and labels unchanged.
- **Export:** `gold-cc6dd6abf21a` in 2 min 16 s: 581,002 feature rows, 581,002 label rows and 7,259 pair rows, all with statistics; each table from build `04f37284`, no rows left out. Read back with boto3 and pyarrow: every checksum and row count equal to the manifest. The exports of sessions 8 and 9 stay.
- **Teardown:** catalog dump 19 s; `terraform destroy` 4 destroyed at 11:09:48 UTC, 9 min 27 s; the leftover check is clean and the kubeconfig is deleted.

| Step | Time | Cost estimate |
|---|---:|---:|
| pre-flight, image build, plan (no cluster) | about 6 min | free tier |
| cluster apply | 6 min 1 s | $0.04 |
| steps 2-10 and the supervisor start | 3 min 17 s | $0.02 |
| gold | 8 min 12 s | $0.05 plus $0.01 Spot |
| export | 2 min 16 s | $0.02 |
| teardown and destroy | 11 min 13 s | $0.07 plus $0.01 Spot |
| export read back (no cluster) | about 1 min | about $0.01 |
| total | about 0.51 cluster-hours | about $0.23 |

The estimates use the same rates as session 8; Billing is read later.
