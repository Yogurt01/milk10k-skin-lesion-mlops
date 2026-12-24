# GKE design: the platform on one zonal cluster, and the full data set

This note plans how the local stack moves to one zonal GKE cluster: MinIO, the Spark Operator, the Flink Kubernetes Operator and the Airflow Helm chart. It also plans how the full ISIC set (above 100 GB) is copied to Cloud Storage and processed there. Nothing here has been run on Google Cloud yet. Versions: [versions.md](versions.md) "GKE block". Data and transfer: [data-plan.md](data-plan.md).

Every cost marked [verify] is an estimate from a price page or a third-party calculator, to be checked against the bill after the first session.

## 1. Choices at a glance

| Topic | Choice | Section |
|---|---|---|
| Project | a new Google Cloud project used only by this platform, with a USD 100 budget alert scoped to it; created by hand from the runbook | §7 |
| Region | `us-central1`, zone `us-central1-a` | §7 |
| Terraform | two roots under `dataplatform/deploy/terraform/`: `base` (kept between sessions: buckets, registry, catalog disk, budget, service accounts) and `cluster` (created and destroyed each session) | §5 |
| Full-set lake | the Iceberg warehouse of the full set on **GCS** (`GCSFileIO`), in the same JDBC catalog; MinIO on GKE serves the sample lake | §3 |
| Catalog | in-cluster PostgreSQL on a small persistent disk owned by the `base` root, kept between sessions | §3.3 |
| Transfer | Storage Transfer Service with a URL list, straight from the public ISIC bucket into GCS; a GCE VM only as the fallback | data-plan §4 |
| Kafka | one `apache/kafka` 4.4.0 broker in KRaft mode as a StatefulSet (the image already pinned); Strimzi not used | §4.4 |
| Flink input | the CDC stack runs on GKE too (clinic-db, Debezium Connect, Apicurio, the writer), so the Flink job is unchanged | §4.4 |
| Airflow | official chart 1.22.0, our Airflow 3.4.1 image, LocalExecutor; every task a KubernetesPodOperator pod through the existing runner factory | §4.5 |
| Feature store on GKE | `feast_materialize` stays in the DAG; Valkey without persistence, filled by the DAG's own materialise | §4.6 |
| Node pools | `core`: 2 × e2-standard-4 on demand; `batch`: e2-standard-4 Spot, 0-1 nodes | §6.1 |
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

The cost of this choice: the full-set tables live in a second warehouse, and the Spark image gains two jars. The same JDBC catalog lists both, as catalogs `lake` (MinIO, S3FileIO) and `lakegcs` (GCS, `GCSFileIO`), so the jobs and the snapshot report see one catalog database.

### 3.3 Catalog

| Option | Cost | Between sessions | Choice |
|---|---|---|---|
| Cloud SQL for PostgreSQL (smallest shared-core) | about $9-10 a month while it exists [verify] | kept | no: costs more than everything else together, and adds a VPC peering or a proxy |
| In-cluster PostgreSQL, data on a dynamically provisioned disk | small | lost on `terraform destroy` of the cluster (or the disk is orphaned and still billed) | no |
| **In-cluster PostgreSQL (the pinned 18.7 image), data on a 10 GiB pd-standard disk created by the `base` root, bound with a static PersistentVolume** | $0.40 a month (10 GiB × $0.04) | kept: the cluster root never owns the disk | **yes** |

`gke-down` also writes a `pg_dump` of the catalog database to the landing bucket, so a lost disk costs a restore, not the tables. If the dump is lost as well, Iceberg can re-register each table from its last metadata file (`system.register_table`). The same PostgreSQL holds the Feast registry database, as in Compose. Airflow keeps its own small database (§4.5).

## 4. Deployments

### 4.1 Layout

```
dataplatform/deploy/
  terraform/base/        buckets, Artifact Registry, catalog disk, budget, service accounts, APIs
  terraform/cluster/     cluster, node pools, Workload Identity bindings
  k8s/                   plain manifests, applied with kustomize (kubectl -k), one folder per namespace
    lake/                MinIO StatefulSet + init Job, catalog-db, Valkey
    stream/              Kafka StatefulSet + topic Job, clinic-db, Debezium Connect, Apicurio, writer, FlinkDeployment
    batch/               SparkApplications (sample silver; full-set unpack, bronze, silver, image statistics, gold)
    airflow/             airflow-db, ServiceAccount for task pods, Role for pod creation
  helm/                  values files: spark-operator.yaml, flink-operator.yaml, airflow.yaml
  scripts/               secrets from .env, image push, session up/down, leftover check, cost log
```

Namespaces: `lake`, `stream`, `batch`, `airflow`, plus `spark-operator` and `flink-operator` for the operators. Each workload gets its own ServiceAccount without a mounted token, except the two that call the Kubernetes API (Airflow's scheduler, the operators).

### 4.2 Images and Artifact Registry

| Image | Where it comes from on GKE | Size today |
|---|---|---|
| Spark runtime (jobs, unpack) | built on the laptop, pushed to Artifact Registry `us-central1-docker.pkg.dev/<project>/milk10k-data` | 3.51 GB (split and trimmed first, §5.2) |
| Flink job image | the same | 3.14 GB (slimmed first) |
| Feast image | the same | 3.9 GB (slimmed first) |
| Airflow image for GKE | the same; the local image plus the Kubernetes provider (12.0.0, already in the constraints file) and the DAGs baked in | about 1.4 GB |
| MinIO server | pulled from `cgr.dev/chainguard/minio` by the pinned digest, **not copied** | 236 MB |
| PostgreSQL, Kafka, Valkey, Apicurio, Debezium Connect, the two operators | pulled from their public registries by digest | |

Artifact Registry lives in the `base` root, so pushes happen once, not per session. Tags are immutable, as in phase 1. The laptop's upload speed decides how long the first push takes. It is measured with the first, smallest image before the rest are pushed.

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
- **Flink job:** a `FlinkDeployment` in application mode runs the Table API job (`flink-lesion-activity`) from the slimmed Flink image, unchanged: source `cdc.clinic.lesion_observations`, sink `stream.lesion-activity`. Checkpoints and savepoints move from the local volume to the sample lake in MinIO (`s3://lakehouse/flink/…`, the Flink S3 plugin that ships in the image under `opt/`).
- **Evidence:** `kubectl get flinkdeployment` RUNNING, the job graph in the Flink UI (port-forward), and window records read from `stream.lesion-activity` with the Kafka CLI.

### 4.5 Spark Operator and Airflow

- **Spark Operator 2.6.1** (kubeflow chart), webhook on: the operator needs it for volumes, node selectors and tolerations on driver and executor pods. It generates its own certificate, so no cert-manager is involved. The operator submits with its bundled Spark 4.2.1 client; the driver and executors run our image with Spark 4.1.4. This mismatch is the first thing session 1 checks (§8).
- **SparkApplications:** `silver-sample` (the batch silver job on the sample, the operator evidence), and the full-set chain `full-unpack` → `full-bronze` → `full-silver` → `full-image-stats` → `full-gold`. Drivers run on `core`, executors on `batch` (Spot). The full-set jobs reach GCS through Workload Identity: Kubernetes ServiceAccount `lake-jobs` in `batch` → Google service account with `roles/storage.objectAdmin` on the lake bucket and `roles/storage.objectViewer` on the landing bucket only. No key file exists.
- **Airflow chart 1.22.0** (the newest release; its default is Airflow 3.2.2):
  - Version: set to `airflowVersion: "3.4.1"` with our image. The chart's templates branch only on `>= 3.0.0`. The unreleased chart on Airflow's main branch already targets 3.4.1, but it is not a release and is not used. Before the session, `helm template` and `helm lint` run on the laptop with these values.
  - Executor: LocalExecutor, as locally.
  - Database: the chart's bundled PostgreSQL (a Bitnami subchart) is switched off; Airflow uses its own `airflow-db` (PostgreSQL 18.7 digest) with a per-session volume. The metadata does not need to outlive a session.
  - Secrets: Fernet key, JWT secret, API secret key and admin password come from existing Secrets made from `.env`. SimpleAuthManager stays, and the UI is only reachable through port-forward.
- **The DAG on GKE:** `lake_batch` with `DP_RUNNER=kubernetes`. The runner factory's Kubernetes branch exists but is untested. It changes in two places:
  1. **Per-task Secret name.** Today it always uses `lake-job-credentials`. It will take the Secret from the task (§4.7), so `feast_materialize` gets `feast-job-credentials` and the other tasks the lake one.
  2. **Volumes.** `/source` is the landing bucket's `sample/` prefix through the Cloud Storage FUSE CSI driver, read-only. `/reports` is a writable FUSE mount of the lake bucket's `reports/` prefix.

  Task pods run in `batch` under a ServiceAccount without a token, with node affinity to `core`.

  KubernetesPodOperator (the same image and argv) is kept rather than switching the Spark tasks to SparkKubernetesOperator. The operator evidence comes from the SparkApplications above, and the DAG stays identical between Compose and GKE.

### 4.6 Feature store on GKE (the items carried from the feature store stage)

| Item | Decision |
|---|---|
| `feast_materialize` in the DAG on GKE | **kept**: one task more for the DAG run, and it shows the feature store working on the cluster. It brings Valkey and the Feast image (slimmed first, §5.3) to GKE. The freshen consumer does not run on GKE: no session needs it, and it would keep the stream stack and the push table busy |
| Online store persistence | **no persistence**: Valkey as a one-replica Deployment without a volume. The DAG's own `feast_materialize` fills it at each run, and a `feast-materialize` Job runs once after the stack starts, so lookups work before the first DAG run. A volume would only last until `terraform destroy`, unless a third kept disk were added. The gold views rebuild in seconds (9 s locally), and `lesion_activity` comes back only from new pushes or a topic replay, so a disk would not even restore it. Same rule locally: the README already says the online store starts empty |
| Push-table upkeep as a daily job | **a second DAG `lake_maintenance`** (`@daily`, paused on creation, no catch-up) with one task `feast_compact` through the same factory and the Feast image: `push_table.py compact` (rewrite small files, expire snapshots older than 60 min, keep 5). When the table has no more snapshots than it keeps, the task does nothing. It runs locally under the orchestration profile and on GKE without changes. It is built and tested locally before the sessions |
| Feast credentials on Kubernetes | Secret `feast-job-credentials` holds exactly the Feast task's set today: lake S3 key pair, catalog account, `FEAST_REGISTRY_DB_USER`/`_PASSWORD`, `VALKEY_PASSWORD`. It is read only by the two Feast tasks through `env_from`, the counterpart of `FEAST_SECRET_ENV`. Lake-only tasks get `lake-job-credentials`, which has no registry or Valkey values |

### 4.7 Secrets

- **Source:** every value stays in `dataplatform/.env` (mode 600). `deploy/scripts/k8s-secrets.sh` builds one Secret per consumer from named variables in `.env`, with `kubectl create secret generic --from-env-file` on a filtered copy in a temporary file (mode 600, removed on exit), then `--dry-run=client -o yaml | kubectl apply -f -`.
- **Hygiene:** no value is printed or passed on a command line, and nothing goes into git.
- **Secrets:** `minio-root`, `lake-job-credentials`, `feast-job-credentials`, `catalog-db`, `clinic-db`, `connect`, `airflow-secrets`, `valkey`.
- **Without secrets:** access to GCS uses Workload Identity, and the nodes pull from Artifact Registry with the node service account's reader role. No JSON key is created anywhere.

## 5. Terraform and the local preparation

### 5.1 Terraform roots

| Root | Resources | Lifetime |
|---|---|---|
| `base` | project APIs; buckets `<project>-dp-landing` (STS target, the zip, the sample package, catalog dumps) and `<project>-dp-lake` (the full-set warehouse, unpacked images, reports): `us-central1`, Standard, uniform access, public access prevention, soft delete off; Artifact Registry `milk10k-data`; the 10 GiB catalog disk; Google service accounts (nodes, lake jobs); the budget; the STS service agent's bucket roles | from the first preparation step to the end of the block |
| `cluster` | zonal cluster (REGULAR channel, Workload Identity, GCS FUSE CSI, master authorized networks), pools `core` and `batch`, Workload Identity bindings | one session |

- **Provider and Terraform:** google provider 8.12.0 (the newest release, as in phase 1) and Terraform 1.17.3.
- **State:** local and gitignored. The paths go into `.gitignore`, one of the two phase 2 lines allowed there. After each apply a copy of the state goes under `DP_DATA_DIR`.
- **Without the state:** the leftover check (§6.5) works from the project, so a lost state cannot hide a running resource.

### 5.2 Spark image: runtime and test images split

- **Change:** `spark/Dockerfile` gains two targets. `runtime` holds the jars, the code layer and the requirements without the `test` group. `test` is built `FROM runtime` and adds pytest with hashes. The GKE jars (`iceberg-gcp-bundle` 1.12.0, the Hadoop GCS connector) join `runtime`, with checksums as for the other jars.
- **Size:** stays about 3.5 GB plus the two jars. The base image is the official Spark 4.1.4 image, and the split is about content, not size.
- **Proof:**
  - `make test-image` passes in the test image.
  - `docker run <runtime> python -c "import pytest"` fails.
  - The lake and batch profiles run bronze → silver → gold and the GX gate on the runtime image.
  - The DAG import tests pass with the new image tags.

### 5.3 Flink and Feast images slimmed

| Image | Today | Technique | Target [estimate] | Proof |
|---|---|---|---|---|
| Flink job image | 3.14 GB (Flink 1.64 GB + CPython, PyFlink, Beam) | multi-stage build: build the venv in a builder stage, copy only `/opt/venv` and CPython into the runtime stage; no compilers, uv or caches; check which Beam extras PyFlink 2.3.1 imports and drop the rest | 2.3-2.6 GB | `make test-flink`, the out-of-order replay test, both Flink jobs submitted and producing windows under the stream profile |
| Feast image | 3.9 GB (built on the 3.51 GB Spark job image) | stop building on the Spark job image: start from the pinned Python 3.12 slim base, add a headless Java 17 runtime, the PyPI `pyspark` 4.1.4 wheel (about 477 MB, the version already in `uv.lock`) and the three lake jars; the freshen consumer keeps not starting a JVM | 1.6-2.0 GB | `make test-feast` (4 tests), `feast-materialize`, `freshen-latency RUNS=1` and `freshen-verify` |

These three run on the laptop under the usual one-stack rule, before the first session. Nothing they change touches phase 1.

## 6. Cluster, cost and sessions

### 6.1 Node pools

| Pool | Machines | What runs there | Why |
|---|---|---|---|
| `core` | 2 × e2-standard-4 (4 vCPU, 16 GB each), on demand, fixed | operators, MinIO, catalog-db, Valkey, Kafka and the CDC stack, Flink JobManager and TaskManager, Airflow and its task pods, Spark drivers | stateful or long-running work must not be preempted during a demo |
| `batch` | 1 × e2-standard-4 Spot, autoscaling 0-1, tainted `batch=spot:NoSchedule` | Spark executors of the full-set jobs | executors are disposable (Spark retries lost tasks); the pool scales to 0 when idle |

- **Memory on `core`:** about 15 GB of the about 26 GB that two nodes offer to pods. That covers about 1.5 GB of GKE system pods and up to 3 GB for one task pod. The stream and batch stacks run in different sessions.
- **CPU quota:** the pools add up to 12 vCPU, the all-regions CPU quota measured in the phase 1 account. The new project's quota is read in the runbook. With 8, the `batch` pool is left out and the full-set jobs run with fewer executors on `core`.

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
| GCS: landing zip 114 GB, unpacked images 114 GB, sample package 2.8 GB | about $4.6 [verify] |
| Artifact Registry, about 6-8 GB after slimming | about $0.6-0.8 [verify] |
| Catalog disk 10 GiB pd-standard | $0.40 |
| Budget, STS | $0 |

### 6.3 Sessions

| | What it proves | Hours up | Gross cost |
|---|---|---:|---:|
| Preparation (no cluster) | `base` applied; budget visible; STS copies the snapshot zip, its metadata and the sample package; manifest written; images pushed | 0 | storage only; Class A writes of the copy under $0.01 |
| Session 1 | cluster up; MinIO with buckets and the sample lake (MinIO); SparkApplication `silver-sample` COMPLETED with its output table (Spark); `lake_batch` with `feast_materialize` succeeds on GKE (Airflow) | about 3 | about $1.2 |
| Session 2 | Kafka, CDC stack and the Flink Operator; FlinkDeployment RUNNING, windows visible (Flink); full-set chain on GCS with counts and timings; `gcloud storage du` above 100 GB (data) | about 4 | about $1.8 (the unpack writes add about $2.9 once) |
| Session 3 (reserve) | re-runs, missing screenshots, anything that failed | about 3 | about $1.2 |

**Total:** about $4-6 for sessions, about $3 once for object writes, and about $6 a month for what is kept. That makes about $15-20 for the block if it takes up to a month: 15-20 % of the USD 100 budget [verify after session 1]. A cluster forgotten for a day costs about $10. That is the main risk, and only the teardown prevents it; the budget alert only reports it.

### 6.4 Image pull time

The job images are 2-4 GB. Image streaming (GKE's `gcfs_config`) lets a pod start before the whole image is pulled. It works only for images in Artifact Registry, which is why our job images live there. The first pod per node still pays for the layers it reads. The session plan counts about 5 minutes of start-up per stack.

### 6.5 Teardown and the cost log

`make -C dataplatform gke-down` does, in order:

1. Dumps the catalog database to the landing bucket.
2. Deletes the FlinkDeployment and the SparkApplications, uninstalls the Helm releases and deletes the namespaces. This removes the dynamically provisioned disks, which `terraform destroy` would not.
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

## 7. Runbook for the new project (for you, by hand; no command here has been run)

1. **Project.** Console → New project, a name without personal details; note the project id only in `dataplatform/.env` (`GKE_PROJECT`). Link the trial billing account.
2. **Budget.** Billing → Budgets & alerts → Create: scope = this project only, amount USD 100, "No credits used" (gross cost), thresholds 25 %, 50 %, 90 %, 100 % actual and 100 % forecasted, e-mail to billing admins. The `base` root also creates the same budget in code. The console one is kept as a second guard that `terraform destroy` cannot remove.
3. **Trial end date.** Read it in Billing → Overview and write it in the cost log. The last session ends at least 7 days before it.
4. **gcloud.** A dedicated configuration (`gcloud config configurations create milk10k-data`), `gcloud auth login`, `gcloud config set project`, then `gcloud auth application-default login` for Terraform. Every later command runs with `CLOUDSDK_ACTIVE_CONFIG_NAME=milk10k-data` (the phase 1 lesson about the auth plugin's token cache).
5. **APIs** (the `base` root enables them; listed here to check): compute, container, artifactregistry, storage, storagetransfer, iam, iamcredentials, cloudresourcemanager, serviceusage, billingbudgets.
6. **Quotas.** IAM & Admin → Quotas, region `us-central1`, and write the values down. The plan needs:
   - `CPUS` (`us-central1`) ≥ 12 and `CPUS_ALL_REGIONS` ≥ 12; with 8, run without the `batch` pool (§6.1).
   - `SSD_TOTAL_GB` ≥ 200: boot disks 150 + session volumes 35.
   - `IN_USE_ADDRESSES` ≥ 3: node addresses.
   - Spot VMs use the normal CPU quota unless a separate preemptible quota is set.
7. **Region and zone.** `us-central1-a`: the cheapest region for these machine types, the one phase 1 measured, and in the same country as the ISIC bucket, which keeps the transfer short. Latency from the laptop matters only for kubectl and port-forwards.
8. **Service accounts** (created by `base`, no keys):
   - nodes: `roles/container.defaultNodeServiceAccount` and Artifact Registry reader on the one repository;
   - lake jobs: object admin on the lake bucket, object viewer on the landing bucket, bound to Kubernetes ServiceAccount `batch/lake-jobs` through Workload Identity;
   - the STS service agent: object admin on the landing bucket only.
9. **Terraform.**
   - Write `terraform.tfvars` for `base` and `cluster` (project id, billing account, your IP for the master authorized network). They are gitignored and kept under `DP_DATA_DIR`, like the state.
   - `make -C dataplatform gke-base-up`, then the STS transfer (`make -C dataplatform gke-transfer`), then the image pushes.
   - Sessions: `make -C dataplatform gke-up` … `gke-down`.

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
| Spark Operator client 4.2.1 vs our Spark 4.1.4 | the driver fails to start or rejects a setting | checked first in session 1 with `silver-sample`. Fallback 1: pin `spec.sparkVersion` and test with spark-operator 2.5.2. Fallback 2: a plain Kubernetes Job running `spark-submit --master k8s://` from our image, recorded as a deviation |
| Airflow chart 1.22.0 is older than Airflow 3.4.1 | a value or template does not fit 3.4 | `helm template`/`helm lint` with our values on the laptop before the session; fallback: Airflow 3.2.2 (the chart's default) for the GKE run only, recorded as a deviation |
| The trial ends | resources stop, evidence missing | trial end date in the cost log; the last session at least 7 days before it |
| A forgotten cluster | about $10 a day | `gke-down` at the end of every session, the leftover check, two budgets |
| The snapshot is replaced at the source | a different file is copied | the manifest records Last-Modified, ETag and CRC64NVME before the transfer; STS fails on a size different from the list |
| Laptop memory (5-6 GiB free) | local builds compete with other stacks | the laptop only runs gcloud, kubectl, Helm and Terraform during sessions; image builds run with no stack up |

## 9. Open questions

1. **Transfer method.** Storage Transfer Service with a URL list instead of a GCE VM, which is a change from the spec (data-plan §4).
2. **Lake on GKE.** Option (b): the full-set warehouse on GCS, the sample lake in MinIO (§3).
3. **Data margin.** Snapshot only (106.25 GiB), or add the 2020 DICOM package (129.28 GiB) and its adapter (data-plan §3).
4. **Flink input.** The CDC stack on GKE (§4.4).
5. **Feature store on GKE.** `feast_materialize` kept, Valkey without persistence, the `lake_maintenance` DAG for push-table upkeep (§4.6).
6. **Terraform.** Two roots with local, gitignored state (§5.1).
7. **Trial end date.** It is needed to fix the session calendar.
