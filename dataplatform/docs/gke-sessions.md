# GKE sessions: cost log

One row per session in the Google Cloud project of the GKE block ([gke-design.md](gke-design.md), steps in [gke-runbook.md](gke-runbook.md)). The cost of a session is read from Billing (Reports, this project, gross cost before credits) at least 24 h after it, because billing data arrives with a delay. Until then the cell says so.

Trial credit ends 2027-02-28. The last session of the block ends by 2027-02-21.

| Date | Session | Created or changed | Leftover check | Cloud Build | Cost |
|---|---|---|---|---|---|
| 2026-12-25 | base, images, snapshot transfer (no cluster) | base root: 26 resources (below); the transfer agent's bucket roles changed (2 added, 1 removed); 4 images; transfer job `isic-snapshot` | clean after the base apply, after the builds and at the end of the session | 4 builds, about 8 build-minutes (free tier: 2,500 a month); 2 failed Airflow attempts, about 1 more minute | to be read from Billing after 24 h |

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

The Airflow image failed twice with the classic build step (31 s and 37 s): the build host's Docker daemon could not unpack a layer of the pinned base. It was built with buildx and a BuildKit container instead, from the same base digest ([gke-runbook.md](gke-runbook.md) step 9). Its tag carries a later commit, because the build config changed.

Registry storage: about 2.97 GB (2.77 GiB), so about $0.23 a month for the part above the free 0.5 GiB, at the rate in the runbook.

### Snapshot transfer

- **Job:** `isic-snapshot`, one-time, HTTP URL list read from a private `gs://` path in the landing bucket through the Storage Transfer API. The list has no MD5 column; STS accepted it.
- **Source state:** a manifest of the HEAD values of both files is kept outside the repository (data plan §4).
- **Result:** SUCCESS in 65 min, 114,085,872,822 bytes at 29.2 MB/s on average, 2 of 2 objects, 0 failures. Both sizes equal the manifest, and the parquet's MD5 equals its source ETag. The per-member CRC-32 check of the zip runs later, in the unpack job.
- **Objects:** they land under `isic-archive.s3.amazonaws.com/snapshots/` in the landing bucket.
- **Storage:** 114 GB in GCS Standard costs about $2.3 a month (data plan §4, an estimate).

Nothing in this session ran on a VM, and no cluster existed.
