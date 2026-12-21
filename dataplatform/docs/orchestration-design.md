# Orchestration design: Airflow

Airflow runs the batch path of the lake as one DAG, `lake_batch`, and a second Jenkins job checks this folder on every push of the `phase2` branch. Versions and sources: [versions.md](versions.md), section "Orchestration stage". Ports: [ports.md](ports.md). Earlier stages: [batch-design.md](batch-design.md) (jobs, GX gate exit codes), [stream-design.md](stream-design.md) §12 (clinic-db writer rows). How to run it: [README](../README.md#orchestration-airflow).

Memory budget: about 6 GB, with Trino, Kafka and Flink off. The DAG does not need them.

## 1. Choices at a glance

| Question | Choice | Why (short) |
|---|---|---|
| Airflow | **3.4.1**, thin image on the **slim** `3.4.1-python3.12` base (digest), plus the Docker and PostgreSQL providers from the official constraints file | the newest stable release when pinned; the slim base is 288 MiB compressed against 657 MiB, and no job runs inside Airflow |
| Executor | **LocalExecutor** (tasks are processes of the scheduler container) | no Redis or worker container; the tasks only start and watch a job container |
| Metadata database | **separate small PostgreSQL** (`airflow-db`, the same PostgreSQL 18.7 digest, 256 MB limit) | §2 |
| Pinning | constraints file committed and hash-checked; no uv lock for Airflow | §2 and versions.md |
| How tasks run jobs | **DockerOperator** on the Spark job image, through a **Docker API proxy** that allows only the calls the operator makes; the job code is baked into the image | §3 |
| GKE later | the same image and argv with **KubernetesPodOperator**; one factory function picks the operator | §3.4 |
| DAG | `lake_batch`: upload → bronze → silver → image_stats → gx_gate → gold → feast_materialize → snapshot_report | §4 |
| clinic-db | the DAG reads **live** clinic data; one GX expectation changed so it holds for live rows; `clinic-reseed` restores the seeded state | §5 |
| Jenkins | a second job `milk10k-phase2` that polls the `phase2` branch on GitHub, like the job of `main`; registered through the Jenkins REST API from files under `dataplatform/ci/`; no file of the main job changes | §6 |
| Auth | SimpleAuthManager with one `admin` user; every Airflow secret set from `.env` | §7 |

## 2. Versions, executor and metadata database

Versions and digests: [versions.md](versions.md) "Orchestration stage". In short: Airflow 3.4.1, base `apache/airflow:slim-3.4.1-python3.12@sha256:905da62b…`, Python 3.12.16 (the same minor version as the Spark and Flink images), providers `docker` 4.6.1 and `postgres` 7.1.2 from `constraints-3.4.1/constraints-3.12.txt`. `cncf-kubernetes` 12.0.0 from the same file is for GKE.

**Image.** `airflow/Dockerfile`: `FROM` the slim digest, then `uv pip install` (uv is in the image) of `apache-airflow==3.4.1` and the two providers with `--constraint constraints-3.12.txt`, so the core can never move, and `uv pip check`. It also creates `/opt/airflow/auth` as the `airflow` user, so the new `airflow-auth` volume belongs to that user. A `test` stage adds pytest from the hashed `airflow/requirements-test.txt`. No Java, Spark or job code in this image: it only schedules. Built size 1.40 GB (base 1.34 GB); test stage 1.41 GB. The official constraints file pins about 20 packages of the slim image at other versions (versions.md lists the ones checked).

**Airflow 3 components**, each its own container as in the Helm chart used on GKE later: `api-server` (UI and REST API, also the Task Execution API that task processes call), `scheduler` (with LocalExecutor it also runs the task processes) and `dag-processor` (parses DAG files; a separate process in Airflow 3). No `triggerer`: no deferrable operator is used.

**Executor: LocalExecutor**, the default of 3.4.1. Tasks run as subprocesses of the scheduler with `parallelism=4`. A pool `spark` with **one slot** keeps two Spark jobs from running at once (each may take up to 3 GB). CeleryExecutor would add Redis and a worker for no gain on one machine. KubernetesExecutor belongs to the GKE deployment.

**Metadata database: a separate PostgreSQL** (`airflow-db`, not published on the host).

| Option | For | Against |
|---|---|---|
| **Separate `airflow-db`** (chosen) | its own lifecycle and backups; `airflow db reset` never touches lake or clinic data; the same shape as the Helm chart's database on GKE | one more container, 37 MiB measured (256 MB limit) |
| database in `catalog-db` (Iceberg JDBC catalog) | one container fewer | couples Airflow migrations and resets with the lake's catalog |
| database in `clinic-db` | one container fewer | mixes a platform component into the source system, which has a CDC publication and is reseeded with `TRUNCATE` |

## 3. How tasks run the jobs

The jobs are `spark-submit` commands (and one `python3` command) in the pinned Spark job image `milk10k-data/spark:4.1.4-iceberg1.12.0-py3.12`, which the make targets start with `docker compose run`. Each task must later run the **same image and command** on GKE with KubernetesPodOperator, so the GKE deployment only swaps the operator.

### 3.1 Options

| Option | How | Reusable on GKE | Security | Other cost |
|---|---|---|---|---|
| **A. DockerOperator + API proxy** (chosen) | Airflow asks the Docker daemon, through a proxy, to start one job container per task (image, argv, two bind mounts, network, memory limit) and waits for its exit code | yes: same image and argv in KubernetesPodOperator | the proxy allows only the calls the operator makes, only from the scheduler, and bind mounts only from the data and reports folders; no exec, pull, build, volume or network calls. **Residual risk:** the proxy cannot filter a create request by its body, so whoever controls the scheduler could still ask for a privileged container. In theory that is root on the host, like the Docker socket of the phase 1 Jenkins (`ci/README.md`) | proxy 14 MiB |
| B. DockerOperator with the raw socket | the same, with the socket mounted into the scheduler | yes | every task process can call the whole Docker API: root on the host from any DAG bug | none |
| C. `spark-submit` into a long-running container | a `spark` container stays up; tasks `docker exec` into it | no (a GKE pod is not exec'd into) | needs the exec API: any command inside a container that holds all lake credentials | an idle 3 GB container all the time |
| D. SparkSubmitOperator | Spark, Java 17 and the Iceberg jars inside the Airflow image; the driver runs in the scheduler container | no (a different image from the jobs) | no socket at all | the Airflow image grows by about 1.5 GB and must follow the Spark image's versions; driver memory lands in the scheduler |
| E. BashOperator `docker compose run` | the make path, called from Airflow | no | raw socket plus the Docker CLI, the Compose file and the whole `.env` inside Airflow | heavier image |
| F. KubernetesPodOperator on a local cluster | minikube or kind | yes, identical | no Docker socket; RBAC per namespace | about 2 GB more; rejected for the 6 GB budget |

A is the only option that keeps the jobs in their pinned image, swaps to GKE in one place, and limits the Docker API to what the operator needs. D is safer (no socket) but breaks "same image on GKE" and doubles the Airflow image. On GKE the residual risk of A goes away: KubernetesPodOperator uses a ServiceAccount limited to one namespace, and Pod Security admission can forbid privileged pods.

### 3.2 The proxy

`wollomatic/socket-proxy` 1.14.0 (digest in versions.md) sits on its own internal network `docker-api`, shared only with the scheduler, and is never published. It runs as uid 65534 with the socket's group added (the Makefile reads the group id with `stat`), with a read-only root file system, all capabilities dropped and `no-new-privileges`. The allowlist comes from the calls in `airflow/providers/docker/operators/docker.py` 4.6.1 (`images`, `create_container`, `attach`, `start`, `wait`, `inspect_container`, `remove_container`, `stop` in `on_kill`) plus the client's version check:

| Method | Path (regex, API version prefix optional) |
|---|---|
| `HEAD`, `GET` | `/_ping`, `/version` |
| `GET` | `/images/json` (is the image there? No pull is allowed: a missing image fails the task) |
| `GET` | `/containers/<id>/json` (the exit code after a failure, §4.3) |
| `POST` | `/containers/create`, `/containers/<id>/(attach\|start\|wait\|stop)` |
| `DELETE` | `/containers/<id>` |

Plus `-allowfrom=airflow-scheduler` and `-allowbindmountfrom=<DP_DATA_DIR>,<DP_REPORTS_DIR>`. Compose fills both folders in from `.env`; they are never committed or printed. `make docker-api-check` runs from the scheduler and checks both sides: ping and version, the image listing, create, inspect and remove of a container with the data folder mounted are allowed; a mount of `/etc`, a container listing, an image pull and an exec are refused with HTTP 403.

### 3.3 Job containers

- **Code in the image.** The make targets bind-mount the job code (`spark/jobs`, `quality`, `ingest`, `reference`) from the working tree. DockerOperator would need host paths of the checkout, and a GKE pod cannot mount the laptop at all. So the Spark image now **copies the code in**: the build context is `dataplatform/`, and an allowlist `.dockerignore` sends only those folders. `make spark-image` tags the image with the git short sha of the last commit that changed them (`-dirty` with uncommitted changes) and sets the label `org.opencontainers.image.revision`. Each task logs the image it runs. The Compose bind mounts stay, so the make targets keep using the working tree. Splitting the runtime and test images is left to the GKE deployment.
- **Mounts:** `/source` (`DP_DATA_DIR`, read-only) and `/reports` (`DP_REPORTS_DIR`, read-write for uid 185 through the existing ACL). Nothing else.
- **Network:** `milk10k-data_default` (MinIO, catalog-db, clinic-db).
- **Secrets:** `private_environment` (DockerOperator neither renders nor logs it), filled when the task runs, from the scheduler's environment: `LAKE_S3_*`, `CATALOG_DB_*`, `CLINIC_READER_*`, the same accounts the make targets give the Spark container. The MinIO root account and the clinic owner account never reach Airflow. The mounts are also built at run time, so neither appears in the parsed DAG.
- `mem_limit=3g` (as the Compose `spark` service), `mount_tmp_dir=False`, `do_xcom_push=False`, labels `dp.stage=orchestration` and `dp.task=<task id>` (the memory sampler names job containers by them). `auto_remove` is `never`: the provider's `success` and `force` modes remove the container in a `finally` block, before its exit code can be read. `LakeJobOperator` reads the code and then removes the container itself, on success and on failure.

### 3.4 One factory, two operators

`airflow/dags/dp_common/runner.py`: `lake_job(task_id, argv, **kw)` returns a `LakeJobOperator` (a small subclass of DockerOperator, §4.3) when `DP_RUNNER=docker` (the default), and a `KubernetesPodOperator` with the same `image` and `cmds`/`arguments` when `DP_RUNNER=kubernetes`. There, the credentials come from a Kubernetes Secret (`env_from`), and the volumes from the GKE design. The Kubernetes provider is imported only in that branch, so the local image does not need it; that branch is not built or tested yet. On GKE the Spark jobs could instead be submitted as `SparkApplication` resources (SparkKubernetesOperator); that choice belongs to the GKE deployment.

## 4. DAG `lake_batch`

### 4.1 Tasks

```
upload_images → bronze → silver → image_stats → choose_gate_input ─┬→ gx_gate → gold → snapshot_report
                                                                    └→ prepare_faults ┘   (demo runs only)
                                                prepare_faults, gx_gate → drop_faults      (demo runs only)
```

| Task | Command in the Spark image | Writes | On unchanged input |
|---|---|---|---|
| `upload_images` | `python3 /opt/dataplatform/ingest/upload_images.py --package-dir /source/{{ params.dataset_id }}` | MinIO `raw` | skips unchanged objects |
| `bronze` | `spark-submit …/jobs/bronze_isic.py --dataset {{ params.dataset_id }}` | `lake.bronze.*` | MERGE skipped, no snapshot |
| `silver` | `spark-submit …/jobs/silver.py` (all datasets; reads clinic-db over JDBC) | `lake.silver.*` | no snapshot; reconciliation checked (exit 1 on a mismatch) |
| `image_stats` | `spark-submit --master local[4] …/jobs/image_stats.py` | `lake.silver.image_stats` | `computed 0` |
| `choose_gate_input` | branch (in Airflow): `["gx_gate"]`, or `["prepare_faults", "gx_gate"]` when `gx_demo_faults` is true | | |
| `prepare_faults` | demo runs only: `spark-submit …/quality/inject_faults.py create` | `lake.gx_faults.*` (throw-away copy) | skipped in normal runs |
| `gx_gate` | `spark-submit …/quality/run_checkpoint.py --namespace {{ 'gx_faults' if params.gx_demo_faults else 'silver' }}`, run directly, not through make | GX results and Data Docs in `/reports/gx` | read-only on the lake |
| `gold` | `spark-submit …/jobs/gold.py` | `lake.gold.*` | `appended_versions 0` |
| `snapshot_report` | `spark-submit …/jobs/snapshot_report.py` | nothing (prints the current snapshot of every silver and gold table and a digest) | the same ids and digest as the run before |
| `drop_faults` | demo runs only: `inject_faults.py drop`, trigger rule `none_skipped`, so it also runs after the gate failed | drops `lake.gx_faults` | skipped in normal runs |

`image_stats` runs before the gate because the gate also validates `silver.image_stats`. The feature store's materialisation, `feast_materialize`, runs between `gold` and `snapshot_report`. It uses the same factory with the Feast image and its own accounts, and no data folder is mounted ([feature-store-design.md](feature-store-design.md) §4). `clinic-reseed` is **not** a task: it needs the clinic owner account, which stays out of Airflow (§5).

### 4.2 Parameters, schedule, retries, idempotency

- **Params** (validated, shown as a form in the trigger dialog): `dataset_id` (string, default `isic2018_task3_train`, pattern `^[a-z0-9_]+$`, so no path can be smuggled into `/source/...`) and `gx_demo_faults` (boolean, default false).
- **Schedule:** `@daily` (a `CronTriggerTimetable` in Airflow 3), `catchup=False`, `max_active_runs=1`, **paused when created**. Unpausing starts the run of the last daily interval at once; later runs follow the schedule and write nothing on unchanged input.
- **Retries:** `retries=2`, `retry_delay=1 min`, and an `execution_timeout` per task (upload 20 min, bronze 15, silver 20, image_stats 30, gate 15, gold 15, snapshot report 10). The Spark jobs cannot tell a data error from a crash by their exit code (an uncaught Python exception also exits 1), so they retry on any non-zero code. Only the gate has a code contract.
- **Concurrency:** pool `spark` with one slot on every job task; `max_active_runs=1` (Iceberg commits on the same tables).
- **Idempotency:** every writer is a MERGE, or insert-only with a `record_hash` delta (batch-design §3.4, §4), so a run on unchanged input creates **no new snapshots**. The last task, `snapshot_report`, prints the current snapshot id of every silver and gold table and a sha256 digest over the sorted `table=snapshot` pairs; two runs compare by one value. It runs only after gold succeeded, so a run stopped by the gate has no report. `make snapshot-report` runs the same job by hand.

### 4.3 The GX gate

`run_checkpoint.py` exit codes (batch-design §6): 0 all suites pass, 1 an expectation failed (data), 2 the checkpoint could not run (infrastructure or configuration).

| Exit code | Gate task | Retries | `gold` | DAG run |
|---|---|---|---|---|
| 0 | success | | runs | success |
| 1 | **failed**, `AirflowFailException` | **none** (retrying cannot fix data) | not run: state `upstream_failed` | failed |
| 2, or any other non-zero (e.g. 137 out of memory) | failed with `AirflowException` | **yes** (2 × 1 min) | runs only if a retry passes | success or failed |

`LakeJobOperator.execute()` calls DockerOperator. On `DockerContainerFailedException` it reads the container's exit code (`inspect_container`), removes the container, and maps the code with the pure function `dp_common/gate.py: gate_outcome(code)` → `pass`, `data_failure` or `infra_error`; host tests cover it without Airflow. Only the gate task uses the mapping; every other task raises `AirflowException` and retries.

**Failed, not skipped.** In Airflow a task whose upstream failed gets the state `upstream_failed` and never starts. A literal `skipped` would need `skip_on_exit_code=1` on the gate, but then the gate shows "skipped" and the run "success", which hides the GX failure. So the gate fails, `gold` is `upstream_failed`, and the run fails.

**A GX-stopped run without touching real silver.** Trigger with `gx_demo_faults=true`. Upload, bronze, silver and image_stats run as usual (nothing is written on unchanged input). The branch then also runs `prepare_faults`, which copies silver into `lake.gx_faults` with the documented faults (`inject_faults.py create`). The gate checks `gx_faults` and exits 1, `gold` is `upstream_failed`, `drop_faults` drops the copy, and the run fails. Real silver and gold keep their snapshot ids (§8). In normal runs the branch skips `prepare_faults`, and the gate's trigger rule `none_failed_min_one_success` lets it run after the skip.

## 5. clinic-db live data

After the stream stage, the writer's rows stay in clinic-db (read-only queries with the reader account, before the first DAG run):

| | Seed | Live |
|---|---:|---:|
| `patients`, `lesions` | 4,986 / 7,470 | 4,986 / 7,470 |
| `visits` | 8,128 | 10,670 (the writer's visits; cancellations are deleted again) |
| `lesion_observations` | 9,812 | 9,867 (+55 first examinations of images that had none) |
| observations with `observed_at` after the ISIC release (2018-08-14) | 0 | 1,573 (re-examinations move `observed_at` to the visit time, plus the 55 new ones) |
| earliest visit | 2015-01-01 07:15 UTC | 2015-01-01 07:15 UTC |

**The rule that changed.** Of the 43 GX expectations, only one did not hold for live rows: `observed_at` ≤ the ISIC release in `silver_clinic_observations`. It would have failed on 1,573 rows. It is now `observed_at` **between the start of the synthetic clinic history and the run's start time + 5 minutes** (`ExpectColumnValuesToBeBetween`). The lower bound is `CLINIC_HISTORY_START` in `quality/suites.py`: the seed's observations start at 2015-01-01 08:27 UTC (checked by generating the seed offline), so a value before it means a broken source. The upper bound means "not in the future": `run_checkpoint.py` computes it from `--run-start` (default: now, UTC) and passes it in as the suite parameter `observed_at_max`, like `expected_images`, so no date is hard-coded. 5 minutes covers clock skew (the writer's `observed_at` can be up to 15 s after the write). The count stays 43.

The other rules hold for live rows: `isic_id` unique and not null (the table's `UNIQUE` and `NOT NULL`), `diameter_mm` 1-100 (the writer clamps to 2-40), `clinic_data_origin` = `synthetic`, equal lesion ids, `event_timestamp ≥ isic_event_timestamp`. No expectation uses a fixed count: `expected_images` is computed from bronze at run time. Silver's reconciliation exits 1 on a mismatch (`batch_rules.reconcile`), but every rule there is an identity between counts of the same run, so live rows reconcile too.

**On live data** (first DAG run; seed values from the batch stage):

| Item | Seeded state | Live |
|---|---:|---:|
| `silver.clinic_observations` | 9,812 | 9,867 |
| `silver.image_clinical` | 10,013 = 9,810 matched + 203 without observation | 10,013 = 9,865 matched + 148 without observation |
| `silver.isic_images`, `silver.image_stats` | 10,013 | 10,013 (release data, no new snapshot) |
| GX on silver | 43 of 43 | 43 of 43 |
| gold versions appended | | image 1,573, lesion 1,538, patient 1,118 (`image_labels` unchanged) |
| gold rows (all versions) | image 10,013, lesion 7,470, patient 4,952 | image 11,586, lesion 9,008, patient 6,070 |

Gold is versioned and insert-only: the changed entities get a new version with a newer `event_timestamp`, and the old versions stay, so point-in-time joins before the writer's rows still return the seed values. The batch-stage numbers and screenshots in the README describe the seeded state; `make clinic-reseed` restores it (with the clinic owner account, by hand, with the connector removed). [gx-results.md](gx-results.md) is generated from the DAG's runs on live data.

## 6. Jenkins job for `phase2`

The job of `main` is defined in phase 1 files: `ci/jenkins/casc.yaml` (JCasC) loads `ci/jenkins/jobs.groovy` (Job DSL) at every start. That defines one Pipeline job, `milk10k`, which reads the `Jenkinsfile` of `main` from GitHub (`cpsScm`, `pollSCM H/5 * * * *`). A second JCasC or Job DSL source would mean changing those files, so the phase 2 job is registered through the **Jenkins REST API** instead, and no phase 1 file changes.

`phase2` is pushed to GitHub after each merge, so the phase 2 job follows the same pattern as phase 1:

1. `dataplatform/ci/phase2-job.xml`: a Pipeline job `milk10k-phase2` from SCM. Git URL of the repository, branch `*/phase2`, script path `dataplatform/ci/Jenkinsfile`, lightweight checkout, `pollSCM H/5 * * * *`, concurrent builds disabled. The URL is a placeholder that the registration script fills in from `git remote get-url origin` (https only), so no account name is committed.
2. `dataplatform/ci/Jenkinsfile` (declarative): **Ruff** (`ruff check` and `ruff format --check`), **Host tests** (`make -C dataplatform test`), **Locks** (`make -C dataplatform check-lock`: both uv projects, the requirements exports and the Airflow constraints hash), **DAG tests** (`make -C dataplatform test-dags`: builds the Airflow test image and runs the DAG tests with `--network none`). The Jenkins image already has uv, make and the Docker CLI. None of these stages needs `.env` or a running service. Timeout 30 min; the last 20 builds are kept.
3. `dataplatform/ci/jenkins_job.sh` (`make jenkins-phase2-lint`, `-register`, `-build`, `-status`). `lint` sends the Jenkinsfile to the declarative linter (`/pipeline-model-converter/validate`). `register` creates the job (`POST /createItem?name=milk10k-phase2`) or updates it (`POST /job/milk10k-phase2/config.xml`). Authentication uses a **Jenkins API token from `dataplatform/.env`** (`JENKINS_USER`, `JENKINS_API_TOKEN`), passed to curl through a temporary netrc file (mode 600, removed on exit), never on the command line; with an API token Jenkins needs no CSRF crumb. The phase 1 admin password file is not read.
4. The job lives in `JENKINS_HOME`, a host folder, so it survives restarts. JCasC's Job DSL creates and updates only the jobs in its own script.
5. The phase 1 job is unchanged: `git diff` against `main` touches no file outside `dataplatform/`. One full `milk10k` build after the registration shows it is still green. The controller has one executor, so the two jobs never run at the same time. Jenkins and Airflow are not run together (memory).

## 7. Services, ports, secrets, memory

| Service | Image | Port (host) | Limit | Peak measured | Notes |
|---|---|---|---:|---:|---|
| `minio`, `minio-init` | as in the lake stage | 18110, 18111 | 1 GB | 292 MiB | |
| `catalog-db` | PostgreSQL 18.7 | 18112 | 256 MB | 21 MiB | |
| `clinic-db` | PostgreSQL 18.7 | 18010 | 256 MB | 23 MiB | |
| `airflow-db` | PostgreSQL 18.7 | not published | 256 MB | 37 MiB | metadata database |
| `airflow-init` | Airflow image | | | one-shot | `airflow db migrate`, pool `spark`, the admin password file |
| `airflow-apiserver` | Airflow image | **18410** → 8080 | 768 MB | 175 MiB | UI and API, `api.workers=1` |
| `airflow-scheduler` | Airflow image | | 1 GB | 533-716 MiB | LocalExecutor task processes inside, `parallelism=4` |
| `airflow-dag-processor` | Airflow image | | 512 MB | 134 MiB | |
| `docker-api-proxy` | socket-proxy 1.14.0 | not published | 64 MB | 14 MiB | internal network with the scheduler only |
| job container (one at a time) | Spark job image | | 3 GB | silver 1,632-1,764 MiB, gold 1,370 MiB, gate 1,232-1,310 MiB | started by the DAG |
| Trino, Kafka, Flink | | | | off | |

**Measured:** one whole normal run sampled every 5 s (`make stats`): **peak 2,739 MiB in total** (2.7 GiB), within the 6 GB budget; Airflow's four services together 879 MiB. A second sample over three runs (including the fault demo) gave the higher values in the ranges above. In these runs `image_stats` had no new image to compute (561 MiB). A full computation took Spark 1.6 GiB in the batch stage, so a first run on new images should peak at about 2.8-2.9 GiB. That is an estimate, not measured under Airflow.

**Auth and secrets.** SimpleAuthManager (Airflow's default, meant for development) with one user `admin`. `airflow-init` writes its password file from `AIRFLOW_ADMIN_PASSWORD` into the `airflow-auth` volume; only that container gets the variable. The api-server mounts the volume read-write, because the auth manager opens the file with `a+` as a lock between workers. Every other secret is set explicitly in every Airflow container, so no component falls back to a generated default: `AIRFLOW_DB_USER` / `AIRFLOW_DB_PASSWORD` (metadata database), `AIRFLOW_FERNET_KEY` (encrypts connections and variables), `AIRFLOW_API_SECRET_KEY` (`[api] secret_key`) and `AIRFLOW_JWT_SECRET` (`[api_auth] jwt_secret`). The api-server signs task tokens with the JWT secret, and the task processes use them, so it must be the same in all containers. `make airflow-secrets` fills only the empty ones with random values, prints only their names, writes through a symlinked `.env` and keeps it at mode 600. The auth manager for GKE is chosen with the Helm chart.

**Tests:**

- host (`make test`): `tests/test_orchestration.py` (`gate_outcome` for 0, 1, 2, 137; the `dataset_id` pattern against the dataset list; the snapshot digest; `airflow_secrets.fill`) and the `observed_at` rule in `tests/test_quality_suites.py` (the parameter, and the rule on seed, live and broken rows).
- Airflow test image (`make test-dags`, 15 tests): no import errors and only `lake_batch` in the DagBag; schedule, `catchup=False`, `max_active_runs=1`, paused at creation; the task order and trigger rules; every job task uses the job image, the `spark` pool, two retries, the proxy URL and no credentials or mounts at parse time; the rendered commands for both parameter sets; the branch; the `dataset_id` validation; `LakeJobOperator` with a fake Docker client (credentials and mounts at run time; exit 1 of the gate → `AirflowFailException`; exit 2 and 137, and exit 1 of another task → `AirflowException`; the exit code is read before the container is removed; a missing setting is named and no container starts).
- CI: the same through the Jenkins job (§6).

## 8. Evidence

All runs used the job image `milk10k-data/spark:4.1.4-iceberg1.12.0-py3.12-bb8c5db` on live clinic data. Logs and task states are kept under `DP_REPORTS_DIR/orchestration/runs/`.

| Run | Parameters | Result | Duration |
|---|---|---|---:|
| 1, scheduled (the last daily interval, started by unpausing) | defaults | success; all tasks green, `prepare_faults` and `drop_faults` skipped | 2 min 41 s |
| 2, manual | defaults | success; nothing written | 2 min 40 s |
| 3, manual | `gx_demo_faults` true | failed: `gx_gate` failed after one attempt (exit 1, `AirflowFailException`; 6 of 21 `silver_isic_images` expectations failed), `gold` and `snapshot_report` upstream_failed, `drop_faults` dropped `lake.gx_faults` | 2 min 33 s |
| 4, manual | defaults | success; nothing written | 2 min 23 s |

**Snapshot ids.** Before the first run the digest was `90d3b6ab…` (the batch stage's snapshots). Run 1 wrote new snapshots of `silver.clinic_observations`, `silver.image_clinical` and three gold tables (the live clinic rows), giving digest `42fa252c37ab33d5b85428dee69ea7f6ad1ab49d3804ae406de753b0c49caec8`. Run 2, `make snapshot-report` right after the fault demo, and run 4 all show the same nine ids and the same digest:

| Table | Snapshot id after runs 1, 2 and 4 |
|---|---|
| `silver.clinic_observations` | 6727199033464763241 |
| `silver.image_clinical` | 3172934022039213833 |
| `silver.image_stats` | 1213821375283760220 |
| `silver.isic_image_duplicates` | 6604174897728157713 |
| `silver.isic_images` | 4363956083522386329 |
| `gold.image_features` | 191914450470880239 |
| `gold.image_labels` | 7499249805574319388 |
| `gold.lesion_features` | 8980880122310245058 |
| `gold.patient_features` | 1787712599083991986 |

In run 2, silver logged `merge: skipped` for every table, `image_stats` computed 0, and gold logged `appended_versions 0` and `write: skipped (no changed feature state)` for all four tables.
