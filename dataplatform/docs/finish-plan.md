# Finish plan (working file)

Plan for the last documentation pass of the data platform: the README, the architecture diagrams, the demo video, the done-check and the list of what is left. It is a working file: it is removed when the pass is finished. Sections 1 to 7 are the plan as reviewed; what the first pass changed is below.

Order of work: a first pass (README, guides, diagrams, one-command demos), then the multi-source extension, then the final pass (README and evidence updated for the extension, the video, the done-check). The video is recorded once, after the extension: local scenes live, GKE scenes from the saved screenshots with narration.

## Done in the first pass

| Plan item | Done |
|---|---|
| One command per stage | `make env`, `make fetch-sample`, `demo-<stage>` and `stop-<stage>` for lake, batch, stream, orchestration, features and freshen; `PROJECT=<name>` gives a separate set of containers and volumes. `down PROFILE=stream` (and `freshen`) left the background writer running and the project network in use; `down` now stops the stage's background jobs too |
| Fresh-clone check | run from a clone outside the repository with `PROJECT=milk10k-fresh`, one stage at a time, every kept command re-run: [README.md](README.md#fresh-clone-run) |
| README | a front page with the overview diagram, the quick start, an evidence table and the known limitations; the stage text moved, tightened, into six run guides indexed in [README.md](README.md) |
| Diagrams | `overview`, `batch-path`, `stream-path`, `gke-deployment` as Mermaid sources with SVGs from `make diagrams` (Mermaid CLI pinned by digest, no network); the repository check covers the folder |
| Postponed list | [postponed.md](postponed.md); the multi-source rows are filled in after that work |
| Video | scene order as in section 4; recorded after the extension | The repository's top-level README gets its data-platform section only after the main project is submitted; until then all of this stays in `dataplatform/`.

## 1. README gaps: one command per local stage

The criterion: from a fresh clone, on the sample data, each local stage starts with one documented command and stops cleanly. Today the README has a "Run it" block per stage. Every block is a list of commands, and none has been tried from a fresh clone.

**Before any stage (common to all).**

| Step | Today | Gap |
|---|---|---|
| `.env` | copy `.env.example`, then set by hand `DP_DATA_DIR`, `DP_REPORTS_DIR`, six lake credentials (`openssl rand -hex 24`), four clinic accounts, two CDC values; `airflow-secrets` and `feast-secrets` fill their own | no single target fills every empty secret; add `make env` (fills the empty secret values with random ones, prints names only, never overwrites a value) and leave only the two folders to set by hand |
| sample data | `uv tool install isic-cli==12.8.0 --with retryable-requests==0.1.2`, then `python3 dataplatform/ingest/fetch_isic_sample.py` (resumable, 2.8 GB) | two commands outside make; add `make fetch-sample` that runs both |
| images | built on first use (`ingest` builds the Spark image) or by hand (`flink-image`, `feast-image`, `airflow-image`, `api-events-image`) | fine as long as each stage target builds what it needs; say how long the first build takes |
| fresh-clone check | never done | one dry run from a clean clone (see open question 2) |

**Per stage.**

| Stage | Start today | Stop today | Depends on | Gap and proposal |
|---|---|---|---|---|
| Lake (MinIO, Iceberg, Trino) | `up PROFILE=lake`, `ingest` (2 commands; about 1 min on the sample) | `down PROFILE=lake` | data, `.env` | close: add `make demo-lake` = up + ingest + one saved Trino query |
| Batch and data quality (Spark, clinic-db, GX) | `up PROFILE=batch`, `clinic-seed`, `clinic-check`, `batch`, `gx`, `gx-fail` (6) | `down PROFILE=batch` | bronze from the lake stage | `make demo-batch` running the six in order; it fails early with a clear message if bronze is missing |
| Stream (CDC, Kafka, Flink) | `flink-image`, `up PROFILE=stream`, `cdc-setup`, `cdc-register`, `writer RATE=1`, both `flink-submit-*`, then `flink-jobs`, `kafka-tail`, `kafka-lag` (up to 10) | `writer-stop`, `flink-stop`, `down PROFILE=stream` | `clinic-seed` from the batch stage | `make demo-stream` (up to both jobs running, `WINDOW=1m`) and `make stop-stream` (writer, jobs, then down). To verify: `down PROFILE=stream` alone may leave the writer running, because it belongs to the `stream-jobs` profile |
| Orchestration (Airflow) | `airflow-secrets`, three image builds, `up PROFILE=orchestration`, `test-dags`, `airflow-unpause`, `airflow-trigger`, `airflow-fault-demo` (7 to 9) | `down PROFILE=orchestration` | data only (the DAG runs the batch path itself) | `make demo-orchestration` (up, trigger one run, wait for it, then the fault run); the UI login stays a manual step |
| Feature store (Feast, Valkey) | `feast-secrets`, `feast-image`, `up PROFILE=features`, `feast-registry-setup`, `feast-apply`, `feast-materialize`, `feast-online` (7) | `down PROFILE=features` | gold from the batch stage | `make demo-features`; the freshen demo (11 commands, profile `freshen`) becomes `make demo-freshen` and `make stop-freshen` |
| Extensions (drift, lineage, scan) | separate blocks, 1 to 6 commands each | `drift-down`, `down PROFILE=features` | the main project's API and MLflow store | keep as they are in a docs file; they are add-ons, not stages |

**README structure.** The README is 556 lines today, with every stage's targets, tables, screenshot commands and evidence inline. Proposal, following the documentation rules of the repository (a short front page, detail in `docs/`):

- `dataplatform/README.md`, about 150 lines: what it is, the overview diagram, a components table with links, quick start (`.env`, `fetch-sample`, then one line per stage with its stop command), tests, layout, an evidence table (section 2), a docs index, known limitations, licence and attribution.
- One run guide per stage in `docs/`, carrying today's README text almost unchanged: `docs/lake.md`, `docs/batch.md`, `docs/stream.md`, `docs/orchestration.md`, `docs/feature-store.md`, `docs/extensions.md`. The `*-design.md` files stay as they are.
- A `docs/README.md` index (one line per file).
- Screenshot commands move to the run guides; screenshots stay where they are and keep their names.

## 2. Evidence per requirement row

Every row of the course's requirement list, with the file that proves it. "README today" says whether the README points to it. All files exist; the gap is mostly the pointer.

| Row | Item | Evidence (files in `docs/images/` unless stated) | README today | Gap |
|---|---|---|---|---|
| R-L1 | MinIO | `lake-minio-buckets.png`, `lake-minio-console.png`, `lake-minio-console-bronze.png`, `lake-minio-console-warehouse.png` | yes, lake section | none |
| R-L2 | Trino | `lake-trino-query-dataset.png`, `-diagnosis.png`, `-licence.png`; `batch-gold-query.png` | yes | none |
| R-L3 | Table format (Iceberg) | `lake-bronze-ddl.png`, `lake-bronze-snapshots.png`; [partition-pruning.md](partition-pruning.md) | yes | partitions are shown in a doc, not a screenshot; enough |
| R-L4 | Spark batch | `batch-gold-query.png` (local); `gke-spark-silver.png`, `gke-spark-full.png` (GKE) | local only | no screenshot of a local Spark run log; the GKE shots cover a run, so point to them |
| R-L5 | Kafka | `stream-cdc-insert.png`, `-update.png`, `-delete.png`, `stream-kafka-lag.png`, `stream-registry-409.png`; `gke-kafka-lag.png`, `gke-cdc-events.png` | local only | none |
| R-L6 | Stream processing with windows | `stream-window-lesion.png`, `stream-window-patient.png`, `stream-flink-watermarks.png`, `stream-flink-watermarks-subtask.png`, `stream-flink-jobs.png`; `gke-window-output.png` | local only | none |
| R-L7 | Data validation (GX) | `batch-gx-pass.png`, `batch-gx-fail.png`, `batch-gx-overview.png`, `batch-gx-fail-terminal.png`; [gx-results.md](gx-results.md) | yes | none |
| R-L8 | Orchestration (Airflow) | `orch-airflow-success.png`, `orch-airflow-gx-stopped.png`, `orch-snapshot-run1.png`, `orch-snapshot-run2.png` | yes | none |
| R-P1 | MinIO on GKE | `gke-pods.png` (MinIO pod Running), `gke-spark-silver.png` (a job on the MinIO sample lake) | no, only through [gke-sessions.md](gke-sessions.md) | README line needed; no shot of the MinIO buckets on GKE (the job output shows the lake is used) |
| R-P2 | Flink on GKE | `gke-flink-running.png`, `gke-window-output.png`, `gke-cdc-events.png`, `gke-kafka-lag.png` | no | README line needed |
| R-P3 | Spark on GKE | `gke-spark-silver.png`, `gke-spark-full.png` | no | README line needed |
| R-P4 | Airflow on GKE | `gke-airflow-dag-run.png` | no | README line needed |
| R-D1 | Data over 100 GB | `gke-lake-size.png` (114.16 GB), `gke-unpack-check.png`, `gke-spark-full.png` (581,002 rows) | no | README line needed |
| (topic) | Feature store | `fs-feast-apply.png`, `fs-online-lookup.png`, `fs-pit-test.png`, `fs-freshen-latency.png`, `fs-airflow-materialize.png`; `gke-feast-freshen.png` | local only | none |
| (cost) | Sessions, teardown, spend | `gke-budget.png`, `gke-billing-2026-12.png`; [gke-sessions.md](gke-sessions.md) | no | README line needed |

Proposal: the README's evidence table has one line per row above, in plain words ("MinIO on GKE", not the row id), each pointing to the run guide or cost-log section that holds the screenshots. No new screenshot is needed for the first pass.

## 3. Architecture diagrams

| Diagram | Shows | Kind | Where it is used |
|---|---|---|---|
| `overview` | sources (ISIC files, clinic-db), the lake (MinIO + Iceberg + JDBC catalog), Trino, Spark, GX, Airflow, Debezium, Kafka + registry, Flink, Feast + Valkey, and the links to the main project (prediction events, MLflow lineage, scan in Jenkins) | structure | README, video scene 1 |
| `batch-path` | upload → bronze → silver (+ clinic-db over JDBC) → image statistics → GX gate (stop on failure) → gold → Feast materialise → snapshot report, as the Airflow DAG runs it | flow over time | `docs/batch.md`, `docs/orchestration.md` |
| `stream-path` | writer → clinic-db → Debezium → Kafka (Avro, registry) → two PyFlink jobs (event-time windows, watermark, late events) → window topics → freshen consumer → Feast push (Valkey and the push table) | flow over time | `docs/stream.md`, `docs/feature-store.md` |
| `gke-deployment` | the GKE cluster (core pool, Spot batch pool), namespaces `lake`, `stream`, `batch`, `airflow`, the two operators, Workload Identity to the GCS buckets (landing, full-set lake), the kept disk `dp-catalog`, Terraform roots `base` and `cluster`, session start and destroy | structure | `docs/gke-design.md`, README (small), video scene 7 |

**Format.** Mermaid source in the repository, with an exported SVG next to it. The Markdown files embed the SVG; the source stays editable in review. The export uses the Mermaid CLI in a container pinned by digest, behind a make target (`make diagrams`), so the SVG can be rebuilt and checked against its source. The overview can later be redrawn by hand in Excalidraw (`overview.excalidraw` + `overview.svg`); the embed line stays the same.

**Where.** `dataplatform/docs/diagrams/<name>.mmd` and `<name>.svg`, with a short `README.md` there. Style as in the main project: one colour per zone (local Compose, Kubernetes, cloud, outside), labelled boxes and no drawn logos, short edge labels with numbered steps on the two flows, one legend per figure, readable at 1000 px.

**Check.** The repository check covers diagram folders for file types, size, external URLs and personal data, but today only the main project's `docs/diagrams/`, and `.mmd` is not an allowed type there (open question 1).

## 4. Demo video

Order of the full flow, about 9 to 10 minutes. Each scene is either a live local run recorded in a terminal or browser, or saved screenshots shown with a short voice-over. Stages switch off camera, since one stack runs at a time. Long steps are run before recording and only their result is shown.

| # | Scene | What is shown | Source | Length | Cluster |
|---:|---|---|---|---:|---|
| 1 | What it is | the overview diagram; the sample and the full set; synthetic clinic data | diagram | 0:40 | no |
| 2 | Lake | `demo-lake`: upload, bronze; MinIO console with the buckets; a Trino query on bronze; the Iceberg snapshot list | local, recorded | 1:00 | no |
| 3 | Batch and GX | `demo-batch`: silver, gold; GX pass, then `gx-fail` with exit 1 and the Data Docs page | local, recorded (image statistics run before) | 1:15 | no |
| 4 | Stream | `demo-stream`: connector RUNNING; decoded CDC insert, update, delete; Flink UI with both jobs and the watermark; window output with `window_start` and `window_end`; lag | local, recorded (jobs running 3 min before) | 1:30 | no |
| 5 | Orchestration | Airflow: the `lake_batch` graph of a green run; the fault run stopped at the GX gate; the snapshot report showing nothing changed on a second run | local, browser, run before recording | 1:00 | no |
| 6 | Feature store | `feast-apply`, materialise, an online lookup; the freshen latency test (a clinic change online within the measured time) | local, recorded | 1:00 | no |
| 7 | On GKE | sessions in screenshots: pods with MinIO, the operators and Airflow; `full-silver` COMPLETED on 581,002 images; lake size 114.16 GB; the DAG run on GKE; both FlinkDeployments RUNNING; CDC events and their windows; Feast freshen; destroy, the leftover check and the billing page | saved screenshots, plus a live `make gke-leftover-check` (no cluster needed) | 1:45 | no |
| 8 | Extensions | drift dashboard, MLflow training-set lineage, Trivy summary | saved screenshots | 0:40 | no |
| 9 | Tests and limits | `make -C dataplatform test`; the Jenkins job; known limitations | local, recorded | 0:30 | no |

No scene needs a new GKE session. A live cluster in the video (for example `kubectl get flinkdeployment` while it runs) would need about an hour of cluster time, about $0.4 at the measured rate, and would add nothing that the screenshots of sessions 2 to 4b do not show. The draft video comes in the first pass; the final one, with the multi-source part, comes after it.

## 5. Done-check

Status: met (the evidence is in the repository), not yet, or waiting for a step by hand (recording, a billing read, a choice).

| Item | Status | Evidence |
|---|---|---|
| Every requirement row has evidence and one README line pointing to it | met | [README evidence table](../README.md#evidence): one line for each of MinIO, Trino, Iceberg, Spark, Kafka, Flink, GX, Airflow, the four GKE deployments and the 100 GB row, plus the multi-source rows |
| Each local stage starts with one documented command on the sample from a fresh clone and stops cleanly | met: all seven stages, multi-source included, from a fresh clone, every command exit 0, no container left (the multi-source card copy found there is fixed) | [README quick start](../README.md#quick-start), [fresh-clone run](README.md#fresh-clone-run) |
| Flink uses event-time windows with watermarks; the output shows window bounds | met | [stream.md, Screenshots](stream.md#screenshots): `stream-flink-watermarks.png`, `stream-window-lesion.png`, `stream-window-patient.png`; on GKE `gke-window-output.png` |
| A GX failure stops the Airflow DAG; one passing and one failing run | met | [orchestration.md, Screenshots](orchestration.md#screenshots): `orch-airflow-success.png`, `orch-airflow-gx-stopped.png` |
| Four GKE deployments evidenced; every session ended with destroy; spend logged and under USD 100 | met, except the billing read of the later sessions, which is done by hand | [gke-sessions.md](gke-sessions.md): a destroy and a leftover check in every session row; about USD 16.5 for the GKE sessions (estimate; billing to be confirmed), USD 9.35 of it billed |
| At least 100 GB in the lake, measured, and processed by Spark on GKE | met | `gke-lake-size.png` (114.16 GB), `gke-spark-full.png` (bronze and silver on 581,002 images); the full set later also went through statistics, dedup and gold ([gke-sessions.md](gke-sessions.md#session-10)) |
| Main project CI green and its parity test passing on the final commit | not yet | the one-off job of [section 8](#8-main-project-ci-on-the-final-commit) runs last, then the normal job once the branch is in `main` |
| No data, secrets, ids or personal paths in git; ISIC licences and attribution in the README | met on this commit (`make hygiene` and the diff scans); the last scan runs on the final commit | [README licence section](../README.md#data-licence-and-attribution), [sources.md](sources.md), [isic2018-citation.md](isic2018-citation.md) |
| README explains install and run in detail; the video shows the technologies and the full flow | README met; the video is recorded by hand | [README](../README.md); the video link is added after the recording |
| Every extension is done with evidence or marked postponed with a reason | met | [extensions.md](extensions.md#evidence) (drift view, training-set lineage, image scan in Jenkins), [multi-source.md](multi-source.md); the rest in [postponed.md](postponed.md) with a reason each |

## 6. Postponed list

Kept in [postponed.md](postponed.md).

## 8. Main project CI on the final commit

The main project's Jenkins job builds `main` only, and this branch is merged into `main` later. So the check runs twice: now as a one-off job on the final commit of this branch, later as the normal job once the branch is in `main`. The one-off job runs the main project's `Jenkinsfile` unchanged; the main job and its files (`ci/jenkins/jobs.groovy`, `ci/jenkins/casc.yaml`) are not touched. It runs last, after the last screenshots and the video link are committed and the branch is pushed.

The job is `milk10k-main-ci-oneoff`, defined in [`ci/main-ci-oneoff-job.xml`](../ci/main-ci-oneoff-job.xml): one commit, given as a full sha when the job is registered; no triggers; the `DEPLOY_GKE` parameter declared off, as in the main job, so the `GKE deploy` stage is skipped by its `when` condition and asks for no approval.

| Step | Command | Check |
|---:|---|---|
| 1 | `git fetch origin && git rev-parse origin/phase2` | the full sha of the pushed head; it equals `git rev-parse phase2` |
| 2 | `docker ps` | no other stack runs (one stack at a time) |
| 3 | `minikube start -p milk10k` ([k8s/README.md](../../k8s/README.md)) | the profile runs; the Kubernetes stage needs it, otherwise the build is UNSTABLE |
| 4 | `make ci-up` | Jenkins healthy on 127.0.0.1:8081; if the Kubernetes stage fails on an expired token, `make ci-kubeconfig` and restart Jenkins ([ci/README.md](../../ci/README.md)) |
| 5 | `make -C dataplatform jenkins-main-oneoff-register SHA=<sha>` | job created for that commit; the script refuses anything but a full sha of a local commit |
| 6 | `make -C dataplatform jenkins-main-oneoff-build` | build queued with `DEPLOY_GKE=false` |
| 7 | `make -C dataplatform jenkins-main-oneoff-status` | SUCCESS; every stage green except `GKE deploy`, shown as skipped |
| 8 | save the evidence | the console log (paths masked), the parity reports (`reports/junit-parity.xml`, `reports/junit-parity-k8s.xml`) and a screenshot of the stage view, into `DP_REPORTS_DIR/main-ci-oneoff/`; the screenshot into `docs/images/` |
| 9 | `make -C dataplatform jenkins-main-oneoff-delete` | job deleted; it must go right away, because the Jenkinsfile's `triggers` block would add polling and a daily build to it after its first build |
| 10 | `docker stop milk10k-ci-jenkins-1`, `make down`, `make k8s-stop` | Jenkins, the main project's Compose stack (started by the Deploy stage) and minikube stopped; `make ci-down` is not used, because it deletes the Jenkins volume |

After the run, the done-check row "Main project CI green" points to the build and the commit. When the branch is in `main`, the normal job's first build of that commit is the second check.

## 7. Effort

Estimates in author hours (hands-on time, not machine time), not measured.

| Part | Work | Hours |
|---|---|---:|
| First pass (before the extension) | review of the README restructure and the six run guides | 1-1.5 |
| | `make env`, `fetch-sample`, the `demo-*` and `stop-*` targets: review, and watching the fresh-clone run | 1-1.5 |
| | diagrams: review of four Mermaid drafts | 0.5-1 |
| | video draft: rehearsal and recording of scenes 1-9 | 2-3 |
| | done-check and postponed list: review | 0.5 |
| | **subtotal** | **5-7.5** |
| Final pass (after the extension) | README, evidence table and run guide for the extension | 0.5-1 |
| | final video (re-record the scenes that changed, add the extension) | 1.5-2 |
| | done-check on the final commit, with the main project's CI | 0.5-1 |
| | optional: overview redrawn in Excalidraw | 1-2 |
| | **subtotal** | **2.5-4 (3.5-6 with the redraw)** |

The planned 4-6 hours for this stage are not enough for both passes together (7.5-11.5 hours), mainly because the video is recorded twice.
