# Orchestration stage design: Airflow

Status: **Part A, design for review (2026-12-19)**. Nothing is built yet. Tasks P2-ORC-01 (Airflow local, pinned), P2-ORC-02 (DAG ingest → silver → GX gate → gold) and P2-ORC-03 (a separate Jenkins job for `phase2`). Versions and sources: [versions.md](versions.md), section "Orchestration stage". Ports: [ports.md](ports.md). Earlier stages: [batch-design.md](batch-design.md) (jobs, GX gate exit codes), [stream-design.md](stream-design.md) §12 (clinic-db writer rows).

Budget (spec S4): about 6 GB, Kafka and Flink off. Trino is off as well: the DAG does not need it.

## 1. Choices at a glance

| Question | Proposal | Why (short) |
|---|---|---|
| Airflow | **3.4.1**, thin image on the **slim** `3.4.1-python3.12` base (digest), plus the Docker and PostgreSQL providers from the official constraints file | newest stable; the slim base is 288 MiB compressed against 657 MiB, and no job runs inside Airflow |
| Executor | **LocalExecutor** (tasks are processes of the scheduler container) | no Redis or worker container; the tasks only start and watch a job container, so they are light; one laptop has no use for Celery's scale-out |
| Metadata database | **separate small PostgreSQL** (`airflow-db`, same PostgreSQL 18.7 digest, 256 MB limit) | see §2 |
| Pinning | constraints file committed and hash-checked; no uv lock for Airflow | §2 and versions.md |
| How tasks run jobs | **DockerOperator** on the existing Spark job image, through a **Docker API proxy** that allows only the calls the operator makes; job code baked into the image | §3 |
| GKE later | the same image and argv with **KubernetesPodOperator**; one factory function picks the operator | §3.4 |
| DAG | `lake_batch`: upload → bronze → silver → image_stats → gx_gate → gold (→ `feast_materialize` in S6) | §4 |
| clinic-db | the DAG reads **live** clinic data; one GX expectation changes so it holds for live rows; `clinic-reseed` stays for reproducible evidence | §5 |
| Jenkins | a second job `milk10k-phase2`, registered through the Jenkins REST API from a definition under `dataplatform/ci/`; **no phase 1 file changes** | §6 |

## 2. Versions, executor and metadata database (A1)

Versions and digests: [versions.md](versions.md) "Orchestration stage". In short: Airflow 3.4.1 (2026-12-11, newest stable on 2026-12-19), base `apache/airflow:slim-3.4.1-python3.12@sha256:905da62b…`, Python 3.12.16 (same minor as the Spark and Flink images), providers `docker` 4.6.1 and `postgres` 7.1.2 from `constraints-3.4.1/constraints-3.12.txt`, later `cncf-kubernetes` 12.0.0 from the same file.

**Image.** `airflow/Dockerfile`: `FROM` the slim digest, `uv pip install` (uv is in the image) of `apache-airflow==3.4.1` plus the two providers with `--constraint airflow/constraints-3.12.txt`, so the core can never move; `USER airflow`. A `test` stage adds pytest from a hashed `airflow/requirements-test.txt`. No Java, Spark or job code in this image: it only schedules.

**Airflow 3 components** (each its own container, as in the Helm chart used on GKE later): `api-server` (UI and REST API, also the Task Execution API that task processes call), `scheduler` (with LocalExecutor it also runs the task processes), `dag-processor` (parses DAG files; separate in Airflow 3). No `triggerer`: no deferrable operators are used.

**Executor: LocalExecutor.** Default of 3.4.1 (`airflow config get-value core executor`). Tasks run as subprocesses of the scheduler; `parallelism=4`, and a pool `spark` with **one slot** keeps two Spark jobs from running at once (each may take up to 3 GB). CeleryExecutor would add Redis and a worker for no gain on one machine. KubernetesExecutor is for the GKE block (the Helm chart), and is not needed locally.

**Metadata database: a separate PostgreSQL** (`airflow-db`, not published on the host). Alternatives:

| Option | For | Against |
|---|---|---|
| **Separate `airflow-db`** (chosen) | isolated lifecycle and backups; can be reset (`airflow db reset`) without touching lake or clinic data; the same shape as the Helm chart's own database on GKE | one more container, about 30-60 MB used (256 MB limit) |
| database in `catalog-db` (Iceberg JDBC catalog) | no extra container | couples Airflow migrations and resets with the lake's catalog; one PostgreSQL user per database still needed |
| database in `clinic-db` | no extra container | mixes a platform component into the source system, which has a CDC publication and is reseeded with `TRUNCATE` |

## 3. How tasks run the jobs (A2)

The jobs already exist as `spark-submit` (and one `python3`) commands in the pinned Spark job image `milk10k-data/spark:4.1.4-iceberg1.12.0-py3.12`, which the make targets start with `docker compose run`. The requirement: the **same image and command** per task must later run on GKE with KubernetesPodOperator, so the GKE block only swaps the operator.

### 3.1 Options

| Option | How | Reusable on GKE | Security (public portfolio) | Other cost |
|---|---|---|---|---|
| **A. DockerOperator + socket proxy** (recommended) | Airflow asks the Docker daemon, through a proxy, to start one job container per task (image, argv, two bind mounts, network, memory limit) and waits for its exit code | yes: same image and argv → KubernetesPodOperator | the proxy allows only the 8 API calls the operator makes, from the scheduler only, and bind mounts only from the data and reports folders; no exec, pull, build, volume or network calls. **Residual risk:** container *create* cannot be filtered by body, so whoever controls the scheduler could still ask for a privileged container. Root-equivalent in theory, like phase 1's Jenkins (documented in `ci/README.md`) | proxy about 10 MB |
| B. DockerOperator with the raw socket | the same, socket mounted into the scheduler | yes | the scheduler and every task process can call the whole Docker API: root on the host from any DAG bug | none |
| C. `spark-submit` into a long-running container | a `spark` container stays up; tasks `docker exec` into it (or SSH) | no (a GKE pod is not exec'd into) | needs the exec API: arbitrary commands inside a container that holds all lake credentials; still the socket | an idle 3 GB container all the time |
| D. SparkSubmitOperator from Airflow | Spark, Java 17 and the Iceberg jars inside the Airflow image; the driver runs in the scheduler container (Python apps cannot use cluster deploy mode on a standalone master) | no (different image from the jobs) | no socket at all (best) | Airflow image grows by about 1.5 GB and must track the Spark image's versions; driver memory spikes land in the scheduler container |
| E. BashOperator `docker compose run` | the make path, called from Airflow | no | raw socket plus the Docker CLI, the Compose file and the whole `.env` inside Airflow | heavier image |
| F. KubernetesPodOperator on a local cluster | minikube/kind locally | yes, identical | no Docker socket; RBAC per namespace | about 2 GB more, couples with phase 1's minikube profile; rejected for the 6 GB budget |

**Recommendation: A.** It is the only option that keeps the jobs in their pinned image, has a one-line swap to GKE, and limits the Docker API to what the operator needs. D is safer (no socket) but breaks "same image on GKE" and doubles the Airflow image. The residual risk of A is stated in the README, with the same wording as the phase 1 Jenkins note. On GKE the risk goes away: KubernetesPodOperator uses a ServiceAccount limited to one namespace, and Pod Security admission can forbid privileged pods.

### 3.2 The proxy

`wollomatic/socket-proxy` 1.14.0 (digest in versions.md), on its own internal network `docker-api` shared only with the scheduler, never published. It runs as uid 65534 with the socket's group added (the Makefile reads the group id with `stat`, as phase 1's `ci-up` does). Allowlist, derived from the calls in `airflow/providers/docker/operators/docker.py` 4.6.1 (`images`, `create_container`, `attach`, `start`, `wait`, `inspect_container`, `remove_container`, `stop` in `on_kill`) plus the client's version check:

| Method | Path (regex, API version prefix optional) |
|---|---|
| `HEAD`, `GET` | `/_ping`, `/version` |
| `GET` | `/images/json` (image present? no pull allowed: a missing image fails the task with a clear message) |
| `GET` | `/containers/<id>/json` (exit code after a failure, §4.3) |
| `POST` | `/containers/create`, `/containers/<id>/(attach\|start\|wait\|stop)` |
| `DELETE` | `/containers/<id>` |

Plus `-allowfrom=airflow-scheduler` and `-allowbindmountfrom=<DP_DATA_DIR>,<DP_REPORTS_DIR>` (values come from `.env` when Compose starts the proxy; they are never committed or printed). Part B checks every call against the proxy log, and that an exec or a pull is refused.

### 3.3 Job containers

- **Code in the image.** Today the job code (`spark/jobs`, `quality`, `ingest`, `reference`) is bind-mounted from the repository. DockerOperator would need host paths of the checkout, and a GKE pod cannot mount the laptop at all. So the runtime Spark image **copies the code in** (build context `dataplatform/`, a `.dockerignore` keeps it small; image label `org.opencontainers.image.revision` = git commit, printed by each task). The Compose bind mounts stay, so the make targets keep using the working tree. `make spark-image` before a DAG run picks up code changes (only the last layers rebuild). This overlaps with P2-GKE-09 (split runtime and test images), which is planned for the GKE block; here only the code layer is added.
- **Mounts:** `/source` (DP_DATA_DIR, read-only) and `/reports` (DP_REPORTS_DIR, read-write, uid 185 via the existing ACL). Nothing else.
- **Network:** `milk10k-data_default` (MinIO, catalog-db, clinic-db).
- **Secrets:** `private_environment` (DockerOperator does not render or log it), filled at execution time from the scheduler's environment: `LAKE_S3_*`, `CATALOG_DB_*`, `CLINIC_READER_*`, the same accounts the make targets give the Spark container. The MinIO root account and the clinic owner account never reach Airflow.
- `mem_limit=3g` (as the Compose `spark` service), `auto_remove="success"` (a failed container is inspected, then removed), `mount_tmp_dir=False`, label `dp.stage=orchestration` (for the memory sampler).

### 3.4 One factory, two operators

`airflow/dags/dp_common/runner.py`: `lake_job(task_id, argv, **kw)` returns a `LakeJobOperator` (a small subclass of DockerOperator, §4.3) when `DP_RUNNER=docker` (default), and a `KubernetesPodOperator` with the same `image` and `cmds/arguments` when `DP_RUNNER=kubernetes`. There, secrets come from a Kubernetes Secret (`env_from`) and the volumes from the GKE design. The import of the Kubernetes provider is lazy, so the local image does not need it. On GKE the Spark jobs could alternatively be submitted as `SparkApplication` resources (SparkKubernetesOperator, P2-GKE-03); that choice belongs to the GKE block.

## 4. DAG `lake_batch` (A3)

### 4.1 Tasks

```
upload_images → bronze → silver → image_stats → [prepare_gate_input] → gx_gate → gold → (feast_materialize, S6)
                                                                          └→ drop_faults (demo runs only, all_done)
```

| Task | Command in the Spark image | Writes | Unchanged input |
|---|---|---|---|
| `upload_images` | `python3 /opt/dataplatform/ingest/upload_images.py --package-dir /source/{{ params.dataset_id }}` | MinIO `raw` | skips unchanged objects |
| `bronze` | `spark-submit .../jobs/bronze_isic.py --dataset {{ params.dataset_id }}` | `lake.bronze.*` | MERGE skipped, no snapshot |
| `silver` | `spark-submit .../jobs/silver.py` (all datasets; reads clinic-db over JDBC) | `lake.silver.*` | no snapshot; reconciliation checked (exit 1 on mismatch) |
| `image_stats` | `spark-submit --master 'local[4]' .../jobs/image_stats.py` | `lake.silver.image_stats` | `computed 0` |
| `prepare_gate_input` | demo runs only: `spark-submit .../quality/inject_faults.py create` | `lake.gx_faults.*` (throw-away copy) | skipped in normal runs (branch) |
| `gx_gate` | `spark-submit .../quality/run_checkpoint.py --namespace {{ 'gx_faults' if params.gx_demo_faults else 'silver' }}`, run directly, not via make | GX results and Data Docs in `/reports/gx` | read-only on the lake |
| `gold` | `spark-submit .../jobs/gold.py` | `lake.gold.*` | `appended_versions 0` |
| `drop_faults` | demo runs only: `inject_faults.py drop`; trigger rule `all_done`, so it also runs after the gate failed | drops `lake.gx_faults` | skipped in normal runs |
| `feast_materialize` | **not created now.** A marked hook in the DAG (`# S6: gold >> lake_job("feast_materialize", [...])`) and in this note; S6 adds it after `gold` (P2-FS-02) | Redis | |

`image_stats` runs before the gate because the gate also validates `silver.image_stats`. `clinic-reseed` is **not** a task: it needs the clinic owner account, which stays out of Airflow (§5).

### 4.2 Parameters, schedule, retries, idempotency

- **Params** (validated, shown as a form in the trigger dialog): `dataset_id` (string, default `isic2018_task3_train`, pattern `^[a-z0-9_]+$`, so no path can be smuggled into `/source/...`), `gx_demo_faults` (boolean, default false).
- **Schedule:** `@daily`, `catchup=False`, `max_active_runs=1`, **paused when created**. Evidence runs are manual triggers. Unpausing gives a daily run that writes nothing on unchanged input, which is the point of the idempotent jobs. (Alternative: `schedule=None`, manual only; open question 6.)
- **Retries:** `retries=2`, `retry_delay=1 min`, per-task `execution_timeout` (upload 20 min, bronze 15, silver 20, image_stats 30, gate 15, gold 15). The Spark jobs cannot tell a data error from a crash by exit code (an uncaught Python exception also exits 1), so they retry on any non-zero code. Only the gate has a code contract.
- **Concurrency:** pool `spark` with 1 slot on every job task; `max_active_runs=1` (Iceberg commits on the same tables).
- **Idempotency:** every writer is a MERGE or insert-only with a `record_hash` delta (batch-design §3.4, §4), so a re-run on unchanged input creates **no new snapshots**. Part B proves it with two consecutive runs and the snapshot ids of all bronze, silver and gold tables before and after (`trino-check C=silver_gold_snapshots`, with Trino started after Airflow is stopped, or a small Spark snapshot report as the last task: open question 9).

### 4.3 The GX gate

`run_checkpoint.py` exit codes (batch-design §6): 0 all suites pass, 1 an expectation failed (data), 2 the checkpoint could not run (infrastructure or configuration).

| Exit code | Gate task | Retries | `gold` | DAG run |
|---|---|---|---|---|
| 0 | success | | runs | success |
| 1 | **failed**, `AirflowFailException` | **none** (retrying cannot fix data) | not run: state `upstream_failed` | failed |
| 2, or any other non-zero (e.g. 137 out of memory) | failed with `AirflowException` | **yes** (2 × 1 min) | runs only if a retry passes | success or failed |

`LakeJobOperator.execute()` calls DockerOperator; on `DockerContainerFailedException` it reads the container's exit code (`inspect_container`, then removes the container) and maps it with the pure function `dp_common/gate.py: gate_outcome(code) -> "pass" | "data_failure" | "infra_error"`, which host tests cover without Airflow. Only the gate task uses the mapping; the other tasks keep plain DockerOperator behaviour.

**"Gold skipped".** In Airflow a task whose upstream failed gets the state `upstream_failed` (it never starts). The other way to get a literal `skipped` would be `skip_on_exit_code=1` on the gate, but then the gate shows "skipped" and the DAG run "success", which hides the GX failure. Proposal: keep `failed` + `upstream_failed` (open question 3).

**GX-stopped demo without touching real silver.** Trigger with `gx_demo_faults=true`: upload, bronze, silver and image_stats run as usual (nothing written on unchanged input). The branch then runs `prepare_gate_input`, which copies silver into `lake.gx_faults` with the documented faults (`inject_faults.py create`). The gate checks `gx_faults` and exits 1, `gold` is `upstream_failed`, `drop_faults` drops the copy, and the run is failed. Real silver and gold keep their snapshot ids (checked in Part B). In normal runs the branch skips `prepare_gate_input`, so the gate uses the trigger rule `none_failed_min_one_success`.

## 5. clinic-db live data (A4)

**State today** (read-only queries on 2026-12-19, after the stream stage; the writer ran several times):

| | Seed (S2) | Now |
|---|---:|---:|
| `lesion_observations` | 9,812 | **9,867** (+55 first examinations of images that had none) |
| observations with `observed_at` after the release instant 2018-08-14 | 0 | **1,573** (re-examinations update `observed_at` to the visit time; plus the 55 new ones) |
| `visits` | 8,128 | 10,670 (+2,542 writer visits; cancellations are deleted again) |
| patients with a visit after 2018-08-14 / lesions with an observation changed after it | 0 / 0 | 1,344 / 1,538 |
| `observed_at` min / max | | 2015-01-01 08:27 / 2026-12-19 04:28 UTC |
| `diameter_mm` min / max | | 1.9 / 39.4 |

**What breaks.** Of the 43 GX expectations, only one: `silver_clinic_observations`: `observed_at` ≤ 2018-08-14 (`quality/suites.py`, `SAMPLE_RELEASE`). It would fail on 1,573 rows. The others hold for live rows (checked against the queries above and `clinic/writer.py`): `isic_id` unique and not null (the table's `UNIQUE` and `NOT NULL`), `diameter_mm` 1-100 (the writer clamps to 2-40), `clinic_data_origin` = `synthetic`, lesion ids equal (the writer uses the image's lesion), `event_timestamp ≥ isic_event_timestamp`. No expectation uses a fixed count: `expected_images` is computed from bronze at run time. **Correction to the S3 note:** silver *does* check its reconciliation and exits 1 on a mismatch (`batch_rules.reconcile`), but every rule is an identity between counts of the same run (e.g. images = matched + without observation), never a fixed number, so live rows reconcile too.

**Proposal (the owner's preference): the DAG reads live clinic data.** The expectation becomes a rule that holds for any correct row:

- `observed_at` **between 2015-01-01 and the run's start time + 5 minutes** (`ExpectColumnValuesToBeBetween`). The lower bound is the start of the synthetic clinic history (the seed's visits start on 2015-01-01; a date before it means a broken source). The upper bound "not in the future" comes in as a suite parameter (`run_started_at`), computed by `run_checkpoint.py` like `expected_images`, so no date of the day is hard-coded. 5 minutes covers clock skew (the writer's `observed_at` can be up to 15 s after the write).
- The expectation count stays 43 (one rule replaced). `SAMPLE_RELEASE` stays in `suites.py` only where still used (if nowhere, it goes).
- `clinic-reseed` stays as the way to reproduce the S2 evidence exactly (owner account, run by hand, connector removed).

**Effects of reading live data:**

| Item | Effect |
|---|---|
| `silver.clinic_observations` | 9,812 → 9,867 rows (+55); 1,573 rows with new values and `observed_at` |
| `silver.isic_images`, `image_stats` | unchanged (10,013; release data) |
| `silver.image_clinical` | still 10,013 rows (left join); matched 9,810 → about 9,865, without observation 203 → about 148 (exact numbers in Part B, because some of the 55 may sit on the 2 dropped duplicates) |
| `event_timestamp` | `clinic_observations`: greatest of the source `updated_at`s, now 2026-12-19 for changed rows; `image_clinical`: greatest(release, clinic) → 2026 for changed or newly matched images (batch-design §3.5 already says so) |
| gold (versioned, insert-only) | new versions appended for changed entities with `event_timestamp` 2026-12-19: images with changed or new observations, the 1,538 lesions, and patients whose visits changed (`n_visits` counts the writer's visits). Old versions stay, so point-in-time joins before 2026 return the seed values. |
| GX | passes with the new rule; the fault demo still fails on the injected `isic_images` faults (6 of 21; the faults do not touch `observed_at`) |
| Earlier evidence | the S2 numbers in the README (10,013 / 9,810 / 9,812, 203 without observation, GX 21/21 on `isic_images`) stay true for the seeded state and stay reproducible with `clinic-reseed` + `batch`. `docs/gx-results.md` is regenerated in Part B (the changed expectation text), and the README says which clinic state each set of numbers belongs to. |

## 6. Jenkins job for `phase2` (A5)

**How phase 1 defines its job** (read only): `ci/jenkins/casc.yaml` (JCasC, `CASC_JENKINS_CONFIG` set in `ci/jenkins/Dockerfile`) loads `ci/jenkins/jobs.groovy` (Job DSL) at every start. It defines one Pipeline job `milk10k` that reads the `Jenkinsfile` of `main` from the public GitHub repository. Both files are baked into the Jenkins image. A second JCasC source or a second Job DSL script would need a change to `casc.yaml`, `jobs.groovy`, the Dockerfile or `ci/compose.yaml`, all phase 1 files. So: **no JCasC change; the phase 2 job is registered through the Jenkins REST API**, which needs no phase 1 edit.

**Second problem: the source.** `phase2` is never pushed, so Jenkins cannot fetch it from GitHub. And the Git plugin refuses checkouts from a local path unless a system property is set (`hudson.plugins.git.GitSCM.ALLOW_LOCAL_CHECKOUT`, which would be a `JAVA_OPTS` change in `ci/compose.yaml`, a phase 1 file) [verify the exact behaviour of the installed git plugin 5.11.0 in Part B].

**Proposal (nothing leaves the machine, no phase 1 file changes):**

1. `make -C dataplatform jenkins-phase2-sync`: a bare mirror of the `phase2` branch under `CI_HOME/jenkins_home/git/milk10k-phase2.git`. Created with `git clone --bare --single-branch --branch phase2`, updated with `git fetch` from the working repository into the mirror. `CI_HOME` defaults to the same value as the root Makefile, and Jenkins sees `JENKINS_HOME` at the same absolute path.
2. `dataplatform/ci/phase2-job.xml`: a Pipeline job `milk10k-phase2` with a short **inline bootstrap script** (sandboxed; it changes rarely). It clones the mirror with the `git` command line (not the Git plugin), prints the commit, then `load`s `dataplatform/ci/phase2.groovy` from that commit. The stages are therefore versioned with the branch. `disableConcurrentBuilds`; no trigger (built on demand after a sync; a `pollSCM` on a local mirror is the same plugin path that is blocked).
3. `dataplatform/ci/phase2.groovy` (scripted stages): **Ruff** (`uv run --project dataplatform --frozen ruff check` and `ruff format --check`); **Host tests** (`make -C dataplatform test`); **Locks** (`make -C dataplatform check-lock`, both uv projects and the Airflow constraints hash); **DAG tests** (`make -C dataplatform test-dags`: builds the Airflow test image and runs the DAG import and integrity tests with `--network none`). The Jenkins image already has uv 0.12.5, make and the Docker CLI. No `.env` is needed for any of these.
4. `make -C dataplatform jenkins-phase2-register`: create or update the job (`POST /createItem?name=milk10k-phase2` or `POST /job/milk10k-phase2/config.xml`, XML body). `jenkins-phase2-build` and `jenkins-phase2-status` start a build and show the result. Authentication with a **Jenkins API token stored in `dataplatform/.env`** (`JENKINS_USER`, `JENKINS_API_TOKEN`), passed to curl via a temporary netrc file (mode 600, removed after), never on the command line. With an API token, no CSRF crumb is needed.
5. The job lives in `JENKINS_HOME` (a host folder), so it survives restarts. JCasC's Job DSL only creates and updates the jobs in its script; it is not a seed job with a "delete unmanaged jobs" action. Part B checks that `milk10k-phase2` is still there after `make ci-down && make ci-up` [verify].
6. "The phase 1 job definition is unchanged and still green": `git diff phase2..orchestration -- ci/ Jenkinsfile` is empty, and one `milk10k` build after the registration is green. The executor count stays 1, so the two jobs never run at the same time.

**Alternative (owner's choice):** push `phase2` to GitHub. Then the job is a plain `cpsScm` Pipeline job like phase 1 (URL plus `*/phase2`, `scriptPath dataplatform/ci/Jenkinsfile`, `pollSCM`), with no mirror and no bootstrap. It needs the owner's OK, because the rules say never push.

**Nothing blocks without a phase 1 edit**, if the bootstrap works as planned. If Part B finds that the sandboxed `load` or the `git` CLI clone is refused, the fallback that needs a phase 1 file is a `-Dhudson.plugins.git.GitSCM.ALLOW_LOCAL_CHECKOUT=true` in `JAVA_OPTS` of `ci/compose.yaml` (the `jenkins.environment.JAVA_OPTS` line). In that case I stop for the owner's decision.

**Memory:** Jenkins has a 2 GiB limit (about 1.3 GiB at a full phase 1 build). The phase 2 job does not need Airflow running, so Jenkins and Airflow are not run together.

## 7. Profile `orchestration`: services, ports, secrets, memory (A6)

| Service | Image | Port (host) | Limit | Expected use | Notes |
|---|---|---|---:|---:|---|
| `minio`, `minio-init` | as S1 | 18110, 18111 | 1 GB | 0.3-0.5 GB | profile list gets `orchestration` |
| `catalog-db` | PostgreSQL 18.7 | 18112 | 256 MB | ≈ 50 MB | as S1 |
| `clinic-db` | PostgreSQL 18.7 | 18010 | 256 MB | ≈ 40 MB | as S2 (`wal_level=logical`) |
| `airflow-db` | PostgreSQL 18.7 | not published | 256 MB | 50-80 MB [verify] | metadata database |
| `airflow-init` | Airflow image | | | one-shot | `airflow db migrate`, the admin password file, pool `spark` |
| `airflow-apiserver` | Airflow image | **18410** → 8080 | 768 MB | 300-500 MB [verify] | UI and API, `api.workers=1` |
| `airflow-scheduler` | Airflow image | | 1 GB | 300-700 MB [verify] | LocalExecutor task processes inside, `parallelism=4` |
| `airflow-dag-processor` | Airflow image | | 512 MB | 200-300 MB [verify] | |
| `docker-api-proxy` | socket-proxy 1.14.0 | not published | 64 MB | ≈ 10 MB | internal network with the scheduler only |
| job container (one at a time) | Spark job image | | 3 GB | 1.1-1.6 GB measured in S1/S2 | started by the DAG |
| Trino, Kafka, Flink | | | | off | |

**Expected peak:** about 3.5-4.2 GB during `image_stats`: lake services 0.5 GB, Airflow 1.0-1.5 GB [verify], one Spark job 1.6 GB. The limits add up to about 7.1 GB, but they are never all reached at once. Measured in Part B with the memory sampler, which is generalised from `stream-stats` and also counts job containers by their label.

**Secrets** (names in `.env.example`, empty; values only in `dataplatform/.env`): `AIRFLOW_DB_USER`, `AIRFLOW_DB_PASSWORD`, `AIRFLOW_ADMIN_PASSWORD` (SimpleAuthManager user `admin`; `airflow-init` writes the password file into a volume, from which the api-server reads it), `AIRFLOW_FERNET_KEY` (encrypts connections and variables in the database), `AIRFLOW_API_SECRET_KEY` (`[api] secret_key`), `AIRFLOW_JWT_SECRET` (`[api_auth] jwt_secret`: the api-server signs task tokens with it, and the scheduler's task processes use them). The last two **must** be set and identical in all Airflow containers, otherwise each process generates its own random value and task processes cannot call the Task Execution API. `make airflow-secrets` fills only the empty ones with random values, never prints them, and keeps `.env` at mode 600. `JENKINS_USER` and `JENKINS_API_TOKEN` (§6) are for the Jenkins registration only. The lake credentials already in `.env` are passed to the scheduler for the job containers (§3.3).

**Make targets** (`dataplatform/Makefile`):

| Target | Does |
|---|---|
| `airflow-secrets` | fill missing Airflow secrets in `.env` (values never shown) |
| `airflow-image`, `airflow-test-image` | build the thin Airflow image / its test stage |
| `up PROFILE=orchestration`, `down PROFILE=orchestration` | start (waits for health; init must exit 0) / stop |
| `airflow-trigger DATASET=`, `airflow-fault-demo` | trigger `lake_batch` / trigger it with `gx_demo_faults=true` |
| `airflow-runs`, `airflow-tasks RUN=` | list runs with their states / task states and try numbers of one run |
| `test-dags` | DAG import and integrity tests in the Airflow test image (`--network none`) |
| `docker-api-check` | prove the proxy allows the operator's calls and refuses `exec`, `pull` and a bind mount from another folder |
| `stats DURATION=` | memory sample (generalised `stream-stats`) |
| `jenkins-phase2-sync`, `-register`, `-build`, `-status` | §6 |

**Tests:**

- host (`make test`): `tests/test_gate.py` (`gate_outcome` for 0, 1, 2, 137, -1), `tests/test_dag_params.py` (the `dataset_id` pattern), and the GX suite change (the observed_at rule as a parameter).
- Airflow test image (`make test-dags`): no import errors in the DagBag; DAG id, schedule, `catchup=False`, `max_active_runs=1`, paused at creation; the task order; every job task uses the pinned image, the `spark` pool and no raw socket URL; the rendered commands for both param sets; `LakeJobOperator` with a fake Docker client: exit 1 → `AirflowFailException`, exit 2 → `AirflowException`, exit 0 → success.
- CI: the same through the Jenkins job (§6).

**Evidence to collect (Part B):** (1) a successful run (all tasks green; gate JSON `success: true`); (2) an idempotent re-run with the same snapshot ids before and after; (3) a GX-stopped run (gate failed with exit 1 and no retry, `gold` upstream_failed, `drop_faults` ran, real silver snapshot ids unchanged); (4) an infrastructure failure of the gate retried (catalog-db stopped during the gate → exit 2 → retry), optional; (5) the proxy refusing `exec` and `pull`; (6) the Jenkins job `milk10k-phase2` green, and one green `milk10k` build; (7) the memory sample; (8) the S2 batch numbers on live data (the A4 table filled in).

**Screenshot commands (for the owner, Part B):** a clean prompt (`PS1='$ '` / `PROMPT='$ '`); the Airflow UI at http://127.0.0.1:18410 (DAG `lake_batch`: the grid of the successful run, the graph of the GX-stopped run, the gate log with the failed expectations); `make -C dataplatform airflow-runs`; the Jenkins UI at http://127.0.0.1:8081, job `milk10k-phase2`, the build's stage view. Exact commands go into the README in Part B.

## 8. Open questions for the owner

1. **Jenkins source of `phase2`:** a local bare mirror under `CI_HOME` with an inline bootstrap (recommended; nothing pushed), or push `phase2` to GitHub (simpler job, same pattern as phase 1)?
2. **Jenkins credential:** an API token in `dataplatform/.env` (recommended; revocable), or reading phase 1's `ci/secrets/jenkins_admin_password` in place at registration time?
3. **Gate failure states:** gate `failed`, gold `upstream_failed`, run `failed` (recommended), or a literal `skipped` for gold?
4. **Job code in the Spark image** (runtime image gets a code layer now; the test/runtime split stays P2-GKE-09). OK?
5. **GX rule for live data:** `observed_at` between 2015-01-01 and run start + 5 min, replacing `≤ 2018-08-14`; `docs/gx-results.md` regenerated; the S2 numbers stay as the seeded-state evidence. OK?
6. **Schedule:** `@daily`, paused at creation, catchup off (recommended), or manual only?
7. **Auth:** SimpleAuthManager locally (light; Airflow calls it a development auth manager), FAB only if the GKE Helm chart needs it?
8. **Phase 1 "still green":** run one full `milk10k` build in Part B (about 10 min of waiting, needs the model package), or accept "definition unchanged" plus its last green build?
9. **Idempotency evidence:** Trino after the runs (`trino-check C=silver_gold_snapshots`, Airflow stopped first), or a small Spark `snapshot_report` task at the end of the DAG (about 30-60 s per run)?

## 9. Time

Part A (2026-12-19): see the stage report; active and waiting time are listed separately there and in the checklist.
