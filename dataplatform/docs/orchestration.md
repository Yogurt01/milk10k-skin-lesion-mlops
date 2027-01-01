# Orchestration: Airflow

Airflow 3.4.1 runs the batch path as one DAG, `lake_batch`: upload, bronze, silver, image statistics, the GX gate, gold, the Feast materialise task and a snapshot report. Each task starts one container of the Spark job image (the Feast image for the materialise task) with the same command as its make target. It goes through a Docker API proxy that allows only the calls the operator makes. The GX gate stops the run on a failed expectation: gold does not run, and the run fails. Design, decisions and measurements: [orchestration-design.md](orchestration-design.md). A second DAG, `multi_source`, runs the multi-source chain on a manual trigger with the same runner: [multi-source.md](multi-source.md#run-it).

![Batch path: the tasks of lake_batch in order, with the GX gate's exits](diagrams/batch-path.svg)

## Run it

Needs `env` and `fetch-sample` once ([quick start](../README.md#quick-start)); `make env` also fills the Airflow secrets. The Feast step needs gold, so run `demo-batch` once before.

```bash
make -C dataplatform demo-orchestration    # job images if missing, one normal lake_batch run, one run stopped by GX
make -C dataplatform stop-orchestration
```

`demo-orchestration` runs, in order:

```bash
make -C dataplatform reports-dir                              # DP_REPORTS_DIR for the GX gate's reports
make -C dataplatform spark-image feast-image airflow-image    # each only when missing; tagged with the commit of their code
make -C dataplatform up PROFILE=orchestration                 # Airflow, MinIO, catalog-db, clinic-db, Valkey, the Docker API proxy
make -C dataplatform feast-registry-setup feast-apply         # the registry the feast_materialize task writes through
make -C dataplatform airflow-trigger                          # a normal run (DATASET=isic2018_task3_train by default)
make -C dataplatform airflow-unpause                          # the DAG is created paused; the run waits until now
make -C dataplatform airflow-wait                             # until no run is queued or running
make -C dataplatform airflow-fault-demo                       # a run that the GX gate stops; real silver is not touched
make -C dataplatform airflow-wait
make -C dataplatform airflow-fault-check                      # fails unless that run stopped at gx_gate
make -C dataplatform airflow-pause                            # the daily schedule off again
make -C dataplatform airflow-runs                             # runs and their states
```

Unpausing also starts the run of the last daily interval when it has none yet, because `catchup` is off and the schedule is `@daily`; on fresh volumes the demo therefore shows two normal runs, the second with nothing to change. Fresh-clone times: [docs index](README.md#fresh-clone-run).

The UI is at <http://127.0.0.1:18410> (user `admin`, password `AIRFLOW_ADMIN_PASSWORD` from `.env`). One run is active at a time, and one Spark job at a time (pool `spark` with one slot).

The DAG reads clinic-db as it is: after the stream stage, that includes the writer's rows. `make -C dataplatform clinic-reseed` (with `CLINIC_DB_USER`, never from Airflow) restores the seeded state.

## Targets

| Target | What it does |
|---|---|
| `airflow-tasks RUN=<run id>` | task states of one run |
| `airflow-log RUN=<run id> TASK=<task> TRY=<n>` | one task's log as plain lines (default `snapshot_report`, attempt 1); logs live in the `airflow-logs` volume, under `dag_id=lake_batch/run_id=<run id>/task_id=<task>/` |
| `snapshot-report` | the current snapshot id of every silver and gold table and one digest over them (read-only; the same job as the DAG's last task) |
| `docker-api-check` | from the scheduler: the operator's calls are allowed; exec, pull, container listing and a bind mount outside the data folders get HTTP 403 |
| `airflow-pause`, `airflow-unpause` | turn the daily schedule off or on |
| `stats DURATION=240` | `docker stats` sample of the services and of the job containers (named `job-<task>`) |
| `test-dags` | DAG import and integrity tests in the Airflow test image, with no network |

The Jenkins job for this folder is [ci/Jenkinsfile](../ci/Jenkinsfile), registered from [ci/phase2-job.xml](../ci/phase2-job.xml); `make -C dataplatform help` lists its `jenkins-phase2-*` targets, which need `JENKINS_USER` and `JENKINS_API_TOKEN` in `.env`.

## Screenshot commands

Use a clean shell prompt (no user, host or folder name in it), e.g. `PS1='$ '` in bash or `PROMPT='$ '` in zsh, and run the commands from the repository root. With the orchestration profile up, one successful run and one fault-demo run done:

| Screenshot | Command |
|---|---|
| Graph of a successful run | UI → Dags → `lake_batch` → Runs → a run with state success → Graph (all tasks green; `prepare_faults` and `drop_faults` skipped) |
| Graph of the run stopped by GX | the same for the run with `gx_demo_faults` true (`gx_gate` failed after one attempt, `gold` and `snapshot_report` upstream_failed, `drop_faults` green) |
| Snapshot report of two runs | `make -C dataplatform airflow-runs`, then `make -C dataplatform airflow-log RUN=<run id> TASK=snapshot_report` for two successful runs (the same digest) |

## Evidence

| Item | Evidence |
|---|---|
| Airflow services, pinned | `airflow/Dockerfile` (slim image by digest, official constraints file with its sha256 checked by `check-lock`), `compose/compose.yaml`; all services healthy, UI answers 200, the admin login works and the default `admin:admin` gets 401 |
| DAG import test | `make test-dags`: 15 passed with `--network none` |
| Run on live clinic data | silver: 9,867 clinic observations (seed 9,812), 10,013 images = 9,865 matched + 148 without observation (seed 9,810 + 203); GX gate 43 of 43 passed; gold appended 1,573 image, 1,538 lesion and 1,118 patient feature versions |
| Run stopped by GX | `gx_gate` exit 1, failed after its first attempt (no retry): 6 of 21 `silver_isic_images` expectations failed on the fault copy; `gold`, `feast_materialize` and `snapshot_report` upstream_failed; `drop_faults` dropped the copy. `make airflow-fault-check` checks these states on the newest fault run and fails on any other outcome; `demo-orchestration` runs it |
| Idempotency | the next run on the same input: 0 new images, no silver snapshot, 0 gold versions; the snapshot report of both runs shows the same nine snapshot ids and digest, and so does a run after the fault demo |
| Memory | one whole run sampled every 5 s: peak 2.7 GiB in total; Spark silver 1.6 GiB, gold 1.3 GiB, GX gate 1.2 GiB; Airflow 0.9 GiB (scheduler 533 MiB, api-server 175 MiB, dag-processor 134 MiB, database 37 MiB) |
| Docker API limited | `make docker-api-check`: 5 allowed, 4 refused with HTTP 403 |
| Jenkins job `milk10k-phase2` | reads `phase2` from GitHub (`ci/phase2-job.xml`, polls every 5 minutes); build #1 passed all stages: Ruff, host tests 84 passed, locks in sync, DAG tests 15 passed; Jenkins memory peak 1,277 MiB of 2 GiB |
| Phase 1 job unchanged | the `milk10k` job config matches the repository root's `ci/jenkins/jobs.groovy`; build #34 is UNSTABLE only because its Kubernetes stage found the local minikube cluster stopped (by design); every other stage passed |

## Screenshots

| What it shows | File |
|---|---|
| Graph of a successful run: all tasks green, the fault branch skipped | [orch-airflow-success.png](images/orch-airflow-success.png) |
| Graph of the run stopped by GX: `gx_gate` failed, `gold` and `snapshot_report` upstream_failed, `drop_faults` green | [orch-airflow-gx-stopped.png](images/orch-airflow-gx-stopped.png) |
| Snapshot report of the first successful run | [orch-snapshot-run1.png](images/orch-snapshot-run1.png) |
| Snapshot report of the next run on the same input: the same nine ids and digest | [orch-snapshot-run2.png](images/orch-snapshot-run2.png) |
| Jenkins: both jobs | [orch-jenkins-jobs.png](images/orch-jenkins-jobs.png) |
| `milk10k-phase2` build #1, all stages green | [orch-jenkins-phase2.png](images/orch-jenkins-phase2.png) |
| `milk10k` build #34: all stages green except Kubernetes (UNSTABLE: the minikube cluster was not running) | [orch-jenkins-phase1.png](images/orch-jenkins-phase1.png) |

