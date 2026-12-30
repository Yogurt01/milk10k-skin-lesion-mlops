# GKE design: the platform on one zonal cluster, and the full data set

This note plans how the local stack moves to one zonal GKE cluster: MinIO, the Spark Operator, the Flink Kubernetes Operator and the Airflow Helm chart. It also plans how the full ISIC set (above 100 GB) is copied to Cloud Storage and processed there. Nothing here has been run on Google Cloud yet. Versions: [versions.md](versions.md) "GKE block". Data and transfer: [data-plan.md](data-plan.md).

Every cost marked [verify] is an estimate from a price page or a third-party calculator, to be checked against the bill after the first session.

## 1. Choices at a glance

| Topic | Choice | Section |
|---|---|---|
| Project | a new Google Cloud project used only by this platform, with a USD 100 budget alert scoped to it (made in the console, credits excluded); created by hand from the runbook | §7, [gke-runbook.md](gke-runbook.md) |
| Region | `us-central1`, zone `us-central1-a` | §7 |
| Terraform | two roots under `dataplatform/deploy/terraform/`: `base` (kept between sessions: buckets, registry, catalog disk, service accounts) and `cluster` (created and destroyed each session); local, gitignored state; a leftover check of every billable resource type after each session | §5 |
| Full-set lake | the Iceberg warehouse of the full set on **GCS** (`GCSFileIO`), in the same JDBC catalog; MinIO on GKE serves the sample lake | §3 |
| Catalog | in-cluster PostgreSQL on a small persistent disk owned by the `base` root, kept between sessions | §3.3 |
| Transfer | Storage Transfer Service with a URL list, straight from the public ISIC bucket into GCS; a GCE VM only as the fallback | data-plan §4 |
| Kafka | one `apache/kafka` 4.4.0 broker in KRaft mode as a StatefulSet (the image already pinned); Strimzi not used | §4.4 |
| Flink input | the CDC stack runs on GKE too (clinic-db, Debezium Connect, Apicurio, the writer), so the Flink job is unchanged | §4.4 |
| Airflow | official chart 1.22.0, our Airflow 3.4.1 image, LocalExecutor; every task a KubernetesPodOperator pod through the existing runner factory | §4.5 |
| Feature store on GKE | `feast_materialize` stays in the DAG; Valkey without persistence, filled by the DAG's own materialise | §4.6 |
| Images | built and pushed by **Cloud Build** from the committed tree (`make cloud-build`); only the build contexts are uploaded (about 0.5 MB) | §4.2 |
| Node pools | `core`: 2 × e2-standard-4 on demand; `batch`: e2-standard-4 Spot, 0-1 nodes; smaller plans for a lower quota; no surge nodes | §6.1 |
| Sessions | 3 sessions of 3-4 hours | §6.3 |
| Cost | sessions about $5-6; storage and registry about $6 a month; total about $15-20, well under USD 100 [verify] | §6 |

## 2. What phase 1 gives and what changes

The phase 1 Terraform (`deploy/terraform/`) is one root without modules: a zonal cluster on the REGULAR channel, a node service account with only `roles/container.defaultNodeServiceAccount` and registry read, Workload Identity, master authorized networks, system-only logging, and a project budget with thresholds 25/50/90/100 % plus a forecast rule. Phase 2 does not import it (phase 1 stays untouched) and has no module to reuse. Its own two roots copy these patterns, with these differences:

- **Two roots, not one.** The full data set (about 228 GB in GCS) and the catalog must outlive a cluster; a single root would destroy them with it.
- **Two node pools.** The phase 1 cluster had one fixed pool for the API.
- **Two more add-ons:** the Cloud Storage FUSE CSI driver (read-only source data for the ingest task, §4.5) and image streaming for the large job images (§6.4).
- **No load balancer.** Every UI (Airflow, Flink, MinIO console) is reached with `kubectl port-forward` on the local port it uses in Compose ([ports.md](ports.md)), so no forwarding rule is ever created.

The phase 1 runbook's lessons are kept: a dedicated gcloud configuration and kube context, and a leftover check that lists by project. A failed listing counts as a failure.

## 3. Lake on GKE

### 3.1 Options

| Criterion | (a) MinIO on GKE holds the full set, on a persistent disk kept between sessions | **(b) Full-set warehouse on GCS; MinIO on GKE holds the sample lake** |
|---|---|---|
| Storage evidence | `mc du` on MinIO: the full set and MinIO in one shot | MinIO: `mc du` and a bucket listing on the sample lake; full set: `gcloud storage du -s` on the lake bucket |
| Data > 100 GB evidence | lake bytes in MinIO | lake bytes in GCS, the same Iceberg catalog, Spark on GKE |
| Disk or bucket | a 250 GiB disk: the 114 GB of images plus room to rewrite. pd-balanced: $25.0 a month and 250 GB of the SSD quota (250 GB measured in the phase 1 account). pd-standard: $10.0 a month, at about 0.12 MB/s per GB read [verify], so a full pass of 114 GB takes about an hour | GCS Standard: 114 GB of images, about $2.3 a month [verify]; one-off writes of 581,007 objects about $2.9 |
| Per session | the disk attaches to one node; MinIO must run on that node's zone; a forgotten disk keeps costing | nothing to attach; the bucket stays |
| Copy time | GCS → MinIO once: 114 GB through one MinIO pod and one disk, about 30-60 min [verify], after the GCS copy | none beyond the unpack job, which writes to GCS directly |
| Catalog | JDBC catalog in-cluster | the same JDBC catalog; the full-set tables use a second catalog name with `GCSFileIO` and a `gs://` warehouse |
| Complexity | a pre-created disk, a static PersistentVolume, zone pinning, MinIO sized for 114 GB | two jars in the Spark image (`iceberg-gcp-bundle`, GCS connector for Hadoop), Workload Identity for the job pods |
| Failure modes | MinIO pod restart in the middle of a full-set job; disk throughput | none new |

### 3.2 Recommendation: (b)

The full-set warehouse goes on GCS. MinIO on GKE keeps the sample lake and the MinIO deployment evidence. Reasons:

- It is about $20 a month cheaper.
- It keeps the 250 GB SSD quota free for the nodes.
- The full set goes straight from the unpack job into the lake, with no second 114 GB copy.
- The spec already counts the lake size with `mc du` **or** `gcloud storage du`.

The cost of this choice: the full-set tables live in a second warehouse, and the Spark image gains two jars. The same JDBC catalog lists both, as catalogs `lake` (MinIO, S3FileIO) and `lakegcs` (GCS, `GCSFileIO`), so the jobs and the snapshot report see one catalog database. The jars are in the runtime image (§5.2).

**What counts as the lake size.** The size that shows "more than 100 GB" is measured on the lake bucket only:

- the unpacked raw objects under `raw/` (113,871,989,515 bytes of JPEG, TIFF and PNG);
- plus the Iceberg tables of the full-set warehouse.

The numbers come from `gcloud storage du -s`, per prefix and in total, stated in bytes, GB and GiB. The zip is never counted. It lives in the landing bucket, which is not part of the lake.

**The zip after the unpack.** It is deleted once the unpack check has passed:

- all 581,007 members read with their CRC-32 checked;
- the member count and the summed member bytes equal data-plan §2.1;
- the object count under `raw/` equals the image count.

Keeping it would cost about $2.3 a month for a second copy of the same bytes. The durable copy is then the unpacked objects in GCS, with the manifest that records the source version. If the zip is needed again, the same STS job copies it again at no transfer charge; the manifest's Last-Modified and ETag show whether the source has changed. The deletion and its check are written in the cost log.

### 3.3 Catalog

| Option | Cost | Between sessions | Choice |
|---|---|---|---|
| Cloud SQL for PostgreSQL (smallest shared-core) | about $9-10 a month while it exists [verify] | kept | no: costs more than everything else together, and adds a VPC peering or a proxy |
| In-cluster PostgreSQL, data on a dynamically provisioned disk | small | lost on `terraform destroy` of the cluster (or the disk is orphaned and still billed) | no |
| **In-cluster PostgreSQL (the pinned 18.7 image), data on a 10 GiB pd-standard disk created by the `base` root, bound with a static PersistentVolume** | $0.40 a month (10 GiB × $0.04) | kept: the cluster root never owns the disk | **yes** |

The last step of each session writes a `pg_dump` of the catalog database (Iceberg catalog and Feast registry) to the lake bucket's `backups/catalog/` prefix (job `catalog-dump`; the jobs' account may write only to the lake bucket, and the prefix is outside `raw/` and the warehouse, so it is not counted in the lake size). A lost disk then costs a restore, not the tables. If the dump is lost as well, Iceberg can re-register each table from its last metadata file (`system.register_table`). The same PostgreSQL holds the Feast registry database, as in Compose. Airflow keeps its own small database (§4.5).

## 4. Deployments

![GKE deployment: the two Terraform roots, the cluster's namespaces and the buckets](diagrams/gke-deployment.svg)

### 4.1 Layout

```
dataplatform/deploy/
  terraform/base/        buckets, Artifact Registry, catalog disk, service accounts, APIs
  terraform/cluster/     cluster, node pools, Workload Identity bindings
  k8s/                   plain manifests, applied with kustomize (kubectl -k), one folder per namespace
    lake/                MinIO StatefulSet + init Job, catalog-db, Valkey
    stream/              Kafka StatefulSet + topic Job, clinic-db, Debezium Connect, Apicurio, writer, FlinkDeployment
    batch/               SparkApplications (sample silver; full-set unpack, bronze, silver, image statistics, gold)
    airflow/             airflow-db (the task pods' account and Role are in batch/, where the pods run)
  helm/                  values files: spark-operator.yaml, flink-operator.yaml, airflow-values.yaml
  scripts/               Secrets and ConfigMaps from .env (k8s_secrets.py), manifest render (k8s_render.py), leftover check
```

Namespaces: `lake`, `stream`, `batch`, `airflow`, plus `spark-operator` and `flink-operator` for the operators. Each workload gets its own ServiceAccount without a mounted token, except those that call the Kubernetes API: Airflow's scheduler, the operators and the Spark drivers (they create their executors).

### 4.2 Images and Artifact Registry

| Image | Where it comes from on GKE | Size (disk use; compressed) |
|---|---|---|
| Spark runtime (jobs, unpack) | built by Cloud Build (target `runtime`), pushed to Artifact Registry `us-central1-docker.pkg.dev/<project>/milk10k-data` | 2.95 GB; 1.09 GB (was 3.51 GB; 1.23 GB, §5.2) |
| Flink job image | the same (target `runtime`, jobs baked in for application mode) | 1.88 GB; 0.64 GB (was 3.14 GB; 1.23 GB, §5.3) |
| Feast image | the same (target `runtime`) | 2.67 GB; 0.91 GB (was 3.9 GB; 1.32 GB, §5.3) |
| Airflow image for GKE | the same (target `kubernetes`): the local image plus the Kubernetes provider 12.0.0 (from the constraints file) and the DAGs baked in | 1.53 GB; 0.33 GB |
| MinIO server | pulled from `cgr.dev/chainguard/minio` by the pinned digest, **not copied** | 236 MB |
| PostgreSQL, Kafka, Valkey, Apicurio, Debezium Connect, the two operators | pulled from their public registries by digest | |

"Disk use" is what `docker image ls` shows locally (unpacked layers plus the stored blobs); "compressed" is the content size, the amount pushed and pulled.

**Cloud Build instead of pushes from the laptop.** The laptop's upload link is slow, and about 3 GB of compressed layers could take hours. `make -C dataplatform cloud-build` runs `gcloud builds submit` once per image, from the committed tree:

- **Upload:** only the build contexts listed in `.gcloudignore` (an allowlist): 81 files, 516,893 bytes. The base images and the packages are downloaded inside Cloud Build.
- **Configs:** `cloudbuild/{spark,flink,feast,airflow}.yaml`. Each has one `docker build` step with BuildKit and the builder pinned by digest, and tags `<image>:<version>-<HEAD short sha>`. `make cloud-build-check` checks them offline.
- **Account:** a service account of its own (`dp-cloud-build`: registry writer, landing-bucket reader, log writer). Logs go to Cloud Logging only. The source upload goes to the landing bucket, so Cloud Build creates no bucket of its own.
- **Machine:** the default pool's `e2-standard-2`, the only type in the free tier of 2,500 build-minutes per month per billing account. Beyond that, $0.006 per minute (<https://cloud.google.com/build/pricing>).
- **Size of the job:** the local builds took 1.4-2.5 minutes each with warm caches, and raised the laptop's memory in use by at most 351 MiB. A cold Cloud Build run downloads the bases first [verify the minutes on the first run].

Artifact Registry lives in the `base` root, so pushes happen once per commit, not per session. Tags are immutable, as in phase 1: a second build of the same commit fails at the push.

**Chainguard (open question on pulls over time).** The self-serve terms do not allow mirroring Chainguard images into a repository manager. For anonymous free pulls nothing is written either way, so the images are pulled from `cgr.dev` directly. If the pinned digest stops resolving, the re-pin procedure in versions.md applies, and the GKE values use the same digest as Compose.

### 4.3 MinIO (sample lake)

- **Deployment:** our own small manifests, not a chart. The MinIO operator repository was archived in March 2026, the server repository in April 2026, and Bitnami charts are avoided. The manifests are:
  - a one-replica StatefulSet with the pinned Chainguard digest, running as uid 65532 with a read-only root;
  - a 20 GiB pd-balanced PersistentVolumeClaim, recreated each session;
  - a ClusterIP Service;
  - a `minio-init` Job on the same image that creates the buckets, the user `lake` and its policy, as Compose does.
- **Credentials:** root and `lake` credentials come from Secrets (§4.7).
- **Evidence:** `kubectl get pods,pvc,svc -n lake`, `mc ls` and `mc du` on `raw` and `lakehouse`, and a Spark read of a lake table from inside the cluster.

### 4.4 Stream: Kafka, CDC, Flink Operator

- **Kafka:**
  - **Chosen:** one broker (KRaft, combined broker and controller) as a StatefulSet with the `apache/kafka` 4.4.0 digest already used in Compose, a 10 GiB volume per session, and a Job that creates the topics with the same settings.
  - **Not chosen: Strimzi 1.4.0.** It supports Kafka 4.4.0, runs KRaft only and would make the cluster definition declarative, but it adds an operator pod, about ten CRDs and its own Kafka images. For one broker that lives three hours, the StatefulSet is less to run and keeps one Kafka image across Compose and GKE.
- **What feeds Kafka:** the CDC stack runs on GKE as in Compose: clinic-db (PostgreSQL 18.7 with `wal_level=logical`, seeded by a Job), Debezium Connect 3.7.1, Apicurio 3.4.1 (KafkaSQL storage) and the writer at 1 event/s.
  - **Not chosen: a replay producer from a saved topic dump.** The Flink job decodes Avro through Apicurio, so a replay would still need Apicurio, with schema ids identical to those in the dump, plus a new producer tool. It would also show less: the CDC path is the part that makes the window output meaningful.
  - **Cost:** about 2.3 GB more memory on the `core` pool (Connect 1.28 GB, Apicurio about 0.4 GB, clinic-db, writer).
- **Flink Kubernetes Operator 1.16.1:** installed from the Apache Helm chart with `webhook.create=false`, so cert-manager is not needed. The webhook only validates and defaults the custom resources; the operator works without it.
- **Flink jobs:** two `FlinkDeployment`s in application mode run the two PyFlink jobs from the slimmed Flink image, unchanged: `flink-lesion-activity` (Table API, `cdc.clinic.lesion_observations` → `stream.lesion-activity`) and `flink-patient-visits` (DataStream API, `cdc.clinic.visits` → `stream.patient-visits`, late events to `stream.late-events`). Checkpoints and savepoints move from the local volume to the sample lake in MinIO (`s3://lakehouse/flink/<job>/`, the Flink S3 plugin that ships in the image under `opt/`). The jobs start after the writer's first change, because Connect creates the CDC topics then. Manifests: `deploy/k8s/stream/`, values `deploy/helm/flink-operator.yaml`; the session scripts are runbook steps 15a and 15b.
- **Evidence:** `kubectl get flinkdeployment` RUNNING, the job graph in the Flink UI (port-forward), and window records read from `stream.lesion-activity` with the Kafka CLI.

### 4.5 Spark Operator and Airflow

- **Spark Operator 2.6.1** (kubeflow chart), webhook on: the operator needs it for volumes, node selectors and tolerations on driver and executor pods. It generates its own certificate, so no cert-manager is involved. The operator submits with its bundled Spark 4.2.1 client; the driver and executors run our image with Spark 4.1.4. This mismatch is the first thing session 1 checks (§8).
- **SparkApplications:** `silver-sample` (the batch silver job on the sample, the operator evidence), and the full-set chain `full-unpack` → `full-bronze` → `full-silver` → `full-image-stats` → `full-gold`. Drivers run on `core`, executors on `batch` (Spot). The full-set jobs reach GCS through Workload Identity: Kubernetes ServiceAccount `lake-jobs` in `batch` → Google service account with `roles/storage.objectAdmin` on the lake bucket and `roles/storage.objectViewer` on the landing bucket only. No key file exists.
- **Airflow chart 1.22.0** (the newest release; its default is Airflow 3.2.2):
  - Version: set to `airflowVersion: "3.4.1"` with our image. The chart's templates branch only on `>= 3.0.0`. The unreleased chart on Airflow's main branch already targets 3.4.1, but it is not a release and is not used.
  - Checked on the laptop: with `deploy/helm/airflow-values.yaml`, `helm lint` passes and `helm template` (`make gke-helm-check`) renders the API server, the DAG processor, the scheduler, the triggerer, StatsD and the migration job, each running the Airflow 3 commands. The chart's default config names the FAB auth manager, which our image does not have, so the values set SimpleAuthManager and turn the chart's user job off. The secrets use the chart's Airflow 3 names (`apiSecretKeySecretName`, `jwtSecretName`).
  - Session-1 check: the migration job completes; every pod is Ready; `airflow version` in the scheduler prints 3.4.1; `lake_batch` parses with `DP_RUNNER=kubernetes` (checked on the laptop in the `kubernetes` image target: 11 tasks, KubernetesPodOperator).
  - Fallback, in order: (1) our own manifests, written from the `helm template` output of these values, so Airflow stays 3.4.1; (2) the chart's default Airflow 3.2.2 for the GKE run only (a 3.2.2 image with the same providers), recorded as a deviation.
  - Executor: LocalExecutor, as locally.
  - Database: the chart's bundled PostgreSQL (a Bitnami subchart) is switched off; Airflow uses its own `airflow-db` (PostgreSQL 18.7 digest) with a per-session volume. The metadata does not need to outlive a session.
  - Secrets: Fernet key, JWT secret, API secret key and admin password come from existing Secrets made from `.env`. SimpleAuthManager stays, and the UI is only reachable through port-forward.
- **The DAG on GKE:** `lake_batch` with `DP_RUNNER=kubernetes`. The runner factory's Kubernetes branch exists but is untested. It changes in two places:
  1. **Per-task Secret name.** Today it always uses `lake-job-credentials`. It will take the Secret from the task (§4.7), so `feast_materialize` gets `feast-job-credentials` and the other tasks the lake one.
  2. **Volumes.** `/source` is the landing bucket's `sample/` prefix through the Cloud Storage FUSE CSI driver, read-only. `/reports` is a writable FUSE mount of the lake bucket's `reports/` prefix.

  Task pods run in `batch` under a ServiceAccount without a token, with node affinity to `core`.

  **The GX gate on GKE.** Locally the gate's operator reads the container's exit code: an expectation failure (exit 1) fails at once, a gate that could not run (exit 2) is retried. A pod's exit code is not read that way, so on GKE the gate task has `retries=0`: an expectation failure would only fail again. The cost is that a transient gate failure is not retried on GKE; the other tasks keep their two retries for transient errors.

  KubernetesPodOperator (the same image and argv) is kept rather than switching the Spark tasks to SparkKubernetesOperator. The operator evidence comes from the SparkApplications above, and the DAG stays identical between Compose and GKE.

### 4.6 Feature store on GKE (the items carried from the feature store stage)

| Item | Decision |
|---|---|
| `feast_materialize` in the DAG on GKE | **kept**: one task more for the DAG run, and it shows the feature store working on the cluster. It brings Valkey and the Feast image (slimmed first, §5.3) to GKE. The freshen consumer does not run on GKE: no session needs it, and it would keep the stream stack and the push table busy |
| Online store persistence | **no persistence**: Valkey as a one-replica Deployment without a volume. The DAG's own `feast_materialize` fills it at each run, and a `feast-materialize` Job runs once after the stack starts, so lookups work before the first DAG run. A volume would only last until `terraform destroy`, unless a third kept disk were added. The gold views rebuild in seconds (9 s locally), and `lesion_activity` comes back only from new pushes or a topic replay, so a disk would not even restore it. Same rule locally: the README already says the online store starts empty |
| Push-table upkeep as a daily job | **a second DAG `lake_maintenance`** (`@daily`, paused on creation, no catch-up) with one task `feast_compact` through the same factory and the Feast image: `push_table.py compact` (rewrite small files, expire snapshots older than 60 min, keep 5). When the table has no more snapshots than it keeps, the task does nothing. It runs locally under the orchestration profile and on GKE without changes. It is built and tested locally before the sessions |
| Feast credentials on Kubernetes | Secret `feast-job-credentials` holds exactly the Feast task's set today: lake S3 key pair, catalog account, `FEAST_REGISTRY_DB_USER`/`_PASSWORD`, `VALKEY_PASSWORD`. It is read only by the two Feast tasks through `env_from`, the counterpart of `FEAST_SECRET_ENV`. Lake-only tasks get `lake-job-credentials`, which has no registry or Valkey values |

### 4.7 Secrets

- **Source:** every value stays in `dataplatform/.env` (mode 600). `deploy/scripts/k8s_secrets.py` builds one Secret per consumer from named variables in `.env` and sends them to `kubectl apply -f -` on stdin; no temporary file is written. The two job Secrets take their variable sets from the DAG's runner (`FEAST_SECRET_ENV` and the lake set), so a task and its Secret cannot drift apart. The same script makes the ConfigMaps from repository files (init scripts, the clinic seed, the table check) and `airflow-dp-env` (image tags and bucket names, which hold the project id).
- **Hygiene:** no value is printed or passed on a command line, and nothing goes into git.
- **Secrets:** `minio-root`, `catalog-db`, `valkey` (lake); `clinic-db` (stream); `lake-job-credentials`, `feast-job-credentials`, `clinic-owner` (the seed only), `catalog-dump` (batch); `airflow-db`, `airflow-metadata`, `airflow-fernet`, `airflow-api-secret`, `airflow-jwt`, `airflow-admin` (airflow). `connect` comes with the stream session.
- **Project id in manifests:** where a name holds it (registry path, bucket names, the catalog disk, the Workload Identity account), the manifests have the placeholder `GKE_PROJECT`; `deploy/scripts/k8s_render.py` fills it in from `.env` into a pipe to `kubectl apply` and refuses to print it to a terminal.
- **Without secrets:** access to GCS uses Workload Identity, and the nodes pull from Artifact Registry with the node service account's reader role. No JSON key is created anywhere.

## 5. Terraform and the local preparation

### 5.1 Terraform roots

| Root | Resources | Lifetime |
|---|---|---|
| `base` | project APIs; buckets `<project>-dp-landing` (STS target, the zip, the sample package, catalog dumps) and `<project>-dp-lake` (the full-set warehouse, unpacked images, reports): `us-central1`, Standard, uniform access, public access prevention, soft delete off; Artifact Registry `milk10k-data`; the 10 GiB catalog disk; Google service accounts without keys (`dp-nodes`, `dp-lake-jobs`, `dp-cloud-build`); the STS service agent's bucket role. The budget is not here: it is made in the console, so no destroy can remove it | from the first preparation step to the end of the block |
| `cluster` | zonal cluster (REGULAR channel, Workload Identity, GCS FUSE CSI, image streaming, master authorized networks, a no-upgrade exclusion for the session), pools `core` and `batch` by `node_plan`, Workload Identity bindings; the kept resources are found by name, not through the base state | one session |

- **Files:** `dataplatform/deploy/terraform/base/` and `…/cluster/`, each with `versions.tf`, `variables.tf`, `main.tf`, `outputs.tf`, `terraform.tfvars.example` and the committed provider lock file.
- **Provider and Terraform:** google provider 8.12.0 (the newest release, as in phase 1); Terraform `>= 1.17.0` (1.17.2 on the laptop). `terraform fmt -check` and `terraform validate` pass for both roots; nothing is applied yet. `validate` warns on the cluster root: `remove_default_node_pool` is deprecated from cluster version 1.36.4-gke.1469000, where `initial_node_count = 0` replaces it. The phase 1 form is kept because it works on every version; the session-1 check reads the cluster version.
- **State:** local and gitignored (the repository's `.gitignore` already ignores `.terraform/`, `*.tfstate*` and `*.tfvars` everywhere, so no line is added). After each apply a copy of the state goes under `DP_DATA_DIR`.
- **Without the state:** the leftover check (§6.5, `make gke-leftover-check`) works from the project, so a lost state cannot hide a running resource.

### 5.2 Spark image: runtime and test images split (done)

- **Change:** `spark/Dockerfile` has two targets:
  - `runtime`: the jars, the code layer and the requirements without the `test` group (`spark/requirements.txt`).
  - `test`: built `FROM runtime`, adds pytest with hashes (`spark/requirements-test.txt`).

  Two GKE jars joined `runtime`, with checksums as for the other jars: `iceberg-gcp-bundle` 1.12.0 (the storage client of `GCSFileIO`) and the shaded Hadoop GCS connector 4.0.12.
- **Trimmed on the way:**
  - The base is the same Spark 4.1.4 build in the variant without the system Python (the jobs run on CPython 3.12 in `/opt/venv`): 351 MB less.
  - The jars get their mode in the `ADD` layer: a later `chmod` had copied all of them into a second 119 MB layer.
  - uv is only a build mount: its 57 MB layer is gone.
- **Size:** 3.51 GB → 2.95 GB on disk, 1.23 GB → 1.09 GB compressed, with the two new jars (117 MB) included. The test image is 2.96 GB.
- **Proof:**
  - `make test-image`: 90 passed, 1 skipped in the test image (`--network none`), as before the split.
  - In the runtime image `import pytest` fails and there is no uv.
  - On the runtime image, `bronze`, `batch` (silver, image statistics, gold) and `gx` ran with the batch profile: 4 suites, 0 failed expectations.
  - `GCSFileIO` and `GoogleHadoopFileSystem` load in a Spark session of the runtime image. A real `gs://` read is a session-1 check.
  - The DAG tests pass (17).

### 5.3 Flink and Feast images slimmed (done)

| Image | Before | What changed | After (disk; compressed) | Proof |
|---|---|---|---|---|
| Flink job image | 3.14 GB; 1.23 GB | multi-stage: an `assemble` stage adds the jars and the venv (uv as a build mount), replaces PyFlink's second copy of the Flink jars (324 MB in `pyflink/lib` and `pyflink/opt`) with links to `/opt/flink`, and removes the optional jars of `/opt/flink/opt` except `flink-python`, the SQL client and the S3 file system (checkpoints in MinIO on GKE); the `runtime` stage copies that file system into one layer and sets the Flink image's configuration again; the job code is the last layer. Beam stays: PyFlink 2.3.1 depends on it | 1.88 GB; 0.64 GB | `make test-flink` 7 passed; `stream-replay-test` passed (both jobs match the reference model, the late visit in the side output); both jobs RUNNING on the session cluster |
| Feast image | 3.9 GB; 1.32 GB | no longer built on the Spark job image: the Temurin 17 JRE image (the same Java build as the Flink base), the Spark install copied from the pinned Spark image (bin, jars, Python libraries), the three lake jars with checksums, the catalog settings, and its own venv; the PyPI `pyspark` is still left out | 2.67 GB; 0.91 GB | `make test-feast` 4 passed; `feast-materialize` (three views) and `feast-online`; `freshen-latency RUNS=1`: 100.7 s commit → online, offline check 1/1 |

The Feast image stays above the 1.6-2.0 GB estimate. Its venv still holds the project's packages that the Feast code does not import (GX, SciPy and their dependencies, about 0.2 GB). A narrower export (group `feast` plus psycopg) is left open.

`freshen-verify` after that run first failed on the online part only: 1,488 of 1,558 lesions differed from their last topic window. Valkey has no persistence, so after the restart it held only the windows pushed since. The online comparison now covers only lesions whose latest window was appended to the topic after Valkey started (its `INFO server` uptime); older ones are counted as skipped. On a fresh freshen profile with 1-minute windows it passed: 84 lesions compared, 0 mismatches, 1,474 skipped; offline every one of 4,248 topic windows was in the table, and retrieval had 0 mismatches.

All builds and checks ran on the laptop, one stack at a time. Memory in use rose by:

- 143 MiB (Spark build), 277 MiB (Flink build) and 351 MiB (Feast build);
- 1.5 GiB for the Spark test run;
- 1.9 GiB for the batch jobs;
- 3.1 GiB for the stream profile with the replay test;
- 3.6 GiB for the features and freshen profiles.

Swap stayed between 2.7 and 3.0 GiB throughout. Nothing changed touches phase 1.

## 6. Cluster, cost and sessions

### 6.1 Node pools

| Pool | Machines | What runs there | Why |
|---|---|---|---|
| `core` | 2 × e2-standard-4 (4 vCPU, 16 GB each), on demand, fixed | operators, MinIO, catalog-db, Valkey, Kafka and the CDC stack, Flink JobManager and TaskManager, Airflow and its task pods, Spark drivers, and up to 3 executors of `sources-image-hashes` (limits equal to requests, inside a core budget that a test checks) | stateful or long-running work must not be preempted during a demo |
| `batch` | 1 × e2-standard-4 Spot, autoscaling 0-1, tainted `batch=spot:NoSchedule` | Spark executors of the full-set jobs, the unpack job | executors are disposable (Spark retries lost tasks) and the unpack resumes from its markers; the pool scales to 0 when idle |

- **Memory on `core`:** about 15 GB of the about 26 GB that two nodes offer to pods. That covers about 1.5 GB of GKE system pods and up to 3 GB for one task pod. The stream and batch stacks run in different sessions.
- **CPU quota:** the pools add up to 12 vCPU, the all-regions CPU quota measured in the phase 1 account. That leaves no headroom, so:
  - The new project's real quotas are read in the runbook (step 6), and `node_plan` in the cluster root follows them:

    | vCPU quota | `node_plan` | Nodes |
    |---|---|---|
    | ≥ 12 | `full` | `core` 2 × e2-standard-4, `batch` 0-1 × e2-standard-4 Spot |
    | 8-11 | `reduced` | `core` 2 × e2-standard-4; the full-set jobs run with fewer executors on `core` |
    | 4-7 | `minimal` | `core` 2 × e2-standard-2; one stack per session |
  - No upgrade can ask for more: both pools have `max_surge = 0, max_unavailable = 1`, so an upgrade replaces a node in place instead of adding one. `auto_upgrade` must stay on with a release channel, so the cluster also carries a maintenance exclusion with no minor or node upgrades for the session (8 hours from the apply), and a night-time window.
  - With an SSD quota under 200 GB the boot disks become `pd-standard` (`boot_disk_type`).

### 6.2 Cost per hour (`us-central1`)

| Item | Per hour |
|---|---:|
| 2 × e2-standard-4 on demand | $0.268 (phase 1 bill: $0.134 per node-hour) |
| 1 × e2-standard-4 Spot, only while the full-set jobs run | about $0.06 [verify: third-party calculator, $0.0588] |
| Zonal cluster management fee | $0.10 (the phase 1 bill shows it in the gross cost; the free tier credit may cover it) |
| Boot disks, 3 × 50 GB pd-balanced | about $0.021 |
| Session volumes (MinIO 20 GiB, Kafka 10 GiB, Airflow DB 5 GiB, pd-balanced) | about $0.005 |
| **Total** | **about $0.40/h, $0.46/h with the Spot node** |

Kept between sessions, per month:

| Item | Per month |
|---|---:|
| GCS: unpacked images 114 GB, Iceberg tables, sample package 2.8 GB (the zip, 114 GB, only until the unpack is verified) | about $2.4 [verify] |
| Artifact Registry, about 6-8 GB after slimming | about $0.6-0.8 [verify] |
| Catalog disk 10 GiB pd-standard | $0.40 |
| Budget, STS | $0 |

### 6.3 Sessions

Session 1 ran: cluster, Spark Operator and Airflow checks, MinIO, the landing bucket in the cluster ([gke-sessions.md](gke-sessions.md)). It was 0.45 cluster-hours, because the lake services and the DAG's Kubernetes runner were not built yet. Session 2 ran the sample through bronze, silver, gold and Feast, then `lake_batch` on GKE, in 2.11 cluster-hours. The rest is planned below, each session inside a 4 h box. Rates from §6.2 at node plan `full`: $0.40 an hour for the two `core` nodes, the zonal fee and the disks, plus $0.06 an hour while the Spot node runs. The costs are estimates; each session's real cost is read from Billing and written in the cost log.

| Session | Tasks and what it proves | Built before it (no cluster) | On the Spot pool | Cluster-hours | Gross cost | Running total |
|---|---|---|---|---:|---:|---:|
| 1 (done) | cluster plan, apply, destroy; Spark Operator 2.6.1 with Spark 4.1.4; Airflow chart 1.22.0 with 3.4.1; MinIO; landing bucket through FUSE | | the version check's executors | 0.45 | about $0.2 | about $0.2 |
| 2 (done) | `silver-sample` COMPLETED with its output tables (Spark Operator); `lake_batch` with `feast_materialize` succeeds on GKE (Airflow, Feast on GKE); catalog on the kept disk, first `pg_dump` | lake services, clinic-db and seed, Valkey, Feast registry, Kubernetes runner volumes and Secrets, session script (runbook step 13), the sample package upload and the Airflow image build | `silver-sample` executors (0.25 h) | 2.11, plus 0.27 for a first attempt stopped after the apply | about $1.0 | about $1.2 |
| 3 (done in part) | full set on GCS: `full-unpack` wrote all 581,007 members, each checked against its CRC-32, with 291 of 291 markers; its final check and `full-bronze` → `full-silver` did not fit before the stop rule ([runbook step 14, What session 3 measured](gke-runbook.md#what-session-3-measured)) | the unpack job, `full-bronze`, `full-silver`, the lake-size step; two unpack fixes in the session (one zip handle per thread; the check's sizes read in parallel) | the unpack (about 2.2 h) | 2.53 | about $1.1, plus about $6.1 once for 1.23 million Class A operations (581,320 writes and 646,689 lists) and about $0.4 of Class B | about $8.8 |
| 3b (done) | the unpack's check passed (581,007 members, 0 mismatches), `full-bronze` (8.2 min) and `full-silver` (10.6 min) COMPLETED on 581,002 images, lake size 114.16 GB = 106.32 GiB; the zip deleted afterwards ([runbook step 14, What session 3b measured](gke-runbook.md#what-session-3b-measured)) | watchdogs, the lake mount without `implicit-dirs`; in the session: the check reads the bucket listing, silver's executors resized | the executors (about 1.3 h) | 1.95 | about $0.9, plus about $0.08 of operations | about $9.8 |
| 4a (done) | Kafka, Apicurio, Flink Operator 1.16.1 and both jobs as `FlinkDeployment`s RUNNING / STABLE on a replay source, checkpoints in MinIO, window records with their bounds, lag 0 ([runbook step 15a](gke-runbook.md#15a-session-4a-kafka-and-both-flink-jobs-on-gke-with-a-replay-source)) | the stream manifests, `flink-operator.yaml` values, the replay job, the window check | none | 0.77 | about $0.3 | about $10.1 |
| 4b (done) | CDC from clinic-db through Debezium into both Flink jobs (window records from change events); the first GKE run of the Feast image `38f5fcb` (`feast-apply`, freshen pushes with lag 0) on a sample lake rebuilt after a guarded catalog reset ([runbook step 15b](gke-runbook.md#15b-session-4b-cdc-feast-and-the-sample-lake)) | Connect, the connector job, writer, freshen consumer, the guarded catalog reset, the change-event check | the sample jobs' executors (about 0.3 h) | 1.44 | about $0.6 | about $10.7 |
| 5 (reserve) | `full-image-stats` → `full-gold` over the full set (not built yet), re-runs, missing screenshots, anything that failed | the two full-set jobs | the executors | up to 3 | up to $1.4 | about $12.1 |

Not a session task: Jenkins does not deploy to GKE. The specification gives Jenkins the phase 2 tests and checks only (`phase2` job, Trivy stage). The synthetic top-up is not needed: the real full set is 114 GB. The `lake_maintenance` DAG (§4.6) is still to be built and tested locally; it needs no cluster.

**Total:** about $12.1 for the sessions and the one-time operations. What is kept costs about $3.2 a month now that the zip is deleted, about $6.5 until the last session. That makes about $19, or about 19 % of the USD 100 budget. A cluster forgotten for a day costs about $10. That is the main risk, and only the teardown prevents it; the budget alert only reports it.

### 6.4 Image pull time

The job images are 2-4 GB. Image streaming (GKE's `gcfs_config`) lets a pod start before the whole image is pulled. It works only for images in Artifact Registry, which is why our job images live there. The first pod per node still pays for the layers it reads. The session plan counts about 5 minutes of start-up per stack.

### 6.5 Teardown and the cost log

The teardown is the end of the session script ([gke-runbook.md](gke-runbook.md) step 13, steps 21-24); a `gke-down` make target is not built. In order:

1. Dumps the catalog database to the lake bucket's `backups/catalog/` prefix (§3.3).
2. Deletes the FlinkDeployment and the SparkApplications, uninstalls the Helm releases and deletes the volume claims. This removes the dynamically provisioned disks, which `terraform destroy` would not. The catalog disk's PersistentVolume has the `Retain` policy, so the disk stays (sessions 1 and 2 checked that no `pvc-` disk is left).
3. Waits until no disk with the cluster's label is left.
4. `terraform destroy` of the `cluster` root.
5. Runs the leftover check.

**Leftover check** (by project, independent of the state): GKE clusters, VM instances, disks (only the named catalog disk expected), snapshots, forwarding rules, target pools, backend services, external addresses, buckets (only the two expected), Artifact Registry repositories (one expected), STS jobs with a running operation (none expected).

**Cost log:** one row per session in `dataplatform/docs/gke-sessions.md`:

- session number;
- start and end time in UTC;
- hours up;
- node-hours per pool;
- what was proven;
- the destroy result and the leftover-check result;
- the next day, gross cost from Billing → Reports grouped by SKU (Savings "None", no account or project id in the shot), and the running total against USD 100.

**End of the block:** `terraform destroy` of the `base` root (buckets emptied first), then the project is deleted. The budget goes with it.

### 6.6 Fallback to a hybrid setup

The original trigger was "the cloud stage over 26 hours" of the first estimate. With the current estimate of 8-12 hours of hands-on work for the whole GKE block, the trigger becomes either of these:

- **The block passes 15 hours of hands-on work** (12 + 25 %) without MinIO, Spark, Flink and Airflow all shown on GKE.
- **MinIO or Airflow on GKE blocks progress** for more than 2 hours of hands-on work.

Then MinIO and Airflow move to a GCE VM running the Compose profiles, while Spark and Flink stay on GKE. The decision and its reason are recorded either way.

## 7. Runbook for the new project

The steps before session 1 are in [gke-runbook.md](gke-runbook.md), with exact commands and a check per step. They cover:

- the gcloud configuration;
- the project and its billing link;
- the console budget (USD 100, credits excluded, 25/50/90/100 % actual and 100 % forecast);
- the trial end date;
- the APIs and the quota reads that choose `node_plan`;
- the base root apply and the key-less service accounts;
- the Cloud Build run;
- the Storage Transfer job;
- the leftover check.

**Region and zone.** `us-central1-a`: the cheapest region for these machine types, the one phase 1 measured, and in the same country as the ISIC bucket, which keeps the transfer short. Latency from the laptop matters only for kubectl and port-forwards.

## 8. Risks and fallbacks

| Risk | What could happen | What we do |
|---|---|---|
| How "> 100 GB" is counted | raw vs unpacked, GB vs GiB, duplicates | the snapshot alone passes in both units (114.09 GB, 106.25 GiB); the report states stored bytes and distinct images; optional margin package (data-plan §3); synthetic top-up only as a labelled fallback |
| Chainguard pulls over time | the pinned digest stops resolving | pull directly by digest; re-pin procedure; never mirrored; fallback the Silo fork named in the spec |
| Source egress | a bill from the data host | checked: anonymous reads of an open-data bucket, no requester-pays; STS agentless transfers are free |
| Disk vs reload per session | a large disk billed between sessions, or a reload each time | avoided: the full set stays in GCS; only the 10 GiB catalog disk is kept |
| Quota | fewer than 12 vCPU, or the SSD quota | read in the runbook; run without the `batch` pool; pd-standard for session volumes |
| Spot preemption | the `batch` node disappears during a full-set job | only executors run there; Spark retries the lost tasks; the jobs are idempotent per input range; fallback: run on `core` |
| Image pull time | slow pod start with 2-4 GB images | slimming before the sessions; Artifact Registry in the same region; image streaming |
| Spark Operator client 4.2.1 vs our Spark 4.1.4 | the driver fails to start or rejects a setting | the first check of session 1: `silver-sample` must reach COMPLETED with its output table. Fallback 1: spark-operator 2.5.2 with `spec.sparkVersion` pinned. Fallback 2: a plain Kubernetes Job running `spark-submit --master k8s://` from our own image (its Spark 4.1.4 client), recorded as a deviation |
| Airflow chart 1.22.0 is older than Airflow 3.4.1 | a value or template does not fit 3.4 | checked on the laptop: lint and template pass with our values (§4.5); session-1 check of the pods and `airflow version`; fallback 1: own manifests from the rendered chart (Airflow stays 3.4.1); fallback 2: Airflow 3.2.2 (the chart's default) for the GKE run only, recorded as a deviation |
| The trial ends | resources stop, evidence missing | trial end date in the cost log; the last session at least 7 days before it |
| A forgotten cluster | about $10 a day | the teardown steps at the end of every session, the leftover check after every session (`make gke-leftover-check`), the console budget |
| The snapshot is replaced at the source | a different file is copied | the manifest records Last-Modified, ETag and CRC64NVME before the transfer; STS fails on a size different from the list |
| Laptop memory (5-6 GiB free) | local builds compete with other stacks | the laptop only runs gcloud, kubectl, Helm and Terraform during sessions; the GKE images are built by Cloud Build; local builds run with no stack up |
| Slow upload from the laptop | pushing about 3 GB of layers takes hours | Cloud Build builds and pushes; the upload is the build contexts only (about 0.5 MB) |

## 9. Decisions

1. **Transfer method.** Storage Transfer Service with a URL list instead of a GCE VM; the VM stays the fallback (data-plan §4).
2. **Lake on GKE.** Option (b): the full-set warehouse and the raw objects on GCS, MinIO on GKE for the sample lake (§3).
3. **Data.** The snapshot only; no DICOM margin package (data-plan §3).
4. **Flink input.** The CDC stack on GKE feeds the Flink job (§4.4).
5. **Feature store on GKE.** `feast_materialize` stays in the DAG, Valkey without persistence (filled by the DAG's materialise), a daily `lake_maintenance` DAG, a separate Feast credentials Secret (§4.6).
6. **Terraform.** Two roots, kept (`base`) and session (`cluster`), with local, gitignored state. The leftover check of every billable resource type runs after each session (§5.1, §6.5).
7. **Images.** Built and pushed with Cloud Build (`gcloud builds submit` with a strict `.gcloudignore`), not from the laptop (§4.2).
8. **Calendar.** The trial ends about two months after the start of the block. The last session ends at least 7 days before that date, which is kept in the cost log.
