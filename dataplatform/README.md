# Data platform

A skin-lesion data platform that feeds the MILK10k model: object storage and lakehouse tables, batch and stream processing, data validation, orchestration and a feature store. It runs as a local Compose stack on a laptop, one stage at a time, on a 10,015-image ISIC sample. Four parts were also deployed on GKE, where Spark processed the full ISIC set (114 GB). Everything lives in this folder, apart from a few small main-project changes listed in [docs/extensions.md](docs/extensions.md#changes-in-the-main-project). This is a course project: research and teaching use only, not a medical device, and the clinic data are synthetic.

![Overview: the services of the local stack and how they connect to the main project](docs/diagrams/overview.svg)

## Components

| Part | What runs | Guide |
|---|---|---|
| Lake | MinIO (pinned by digest), Iceberg 1.12.0 tables in a JDBC catalog on PostgreSQL 18.7, Trino 484 | [docs/lake.md](docs/lake.md) |
| Batch and data quality | Spark 4.1.4 jobs (bronze, silver, image statistics, gold), a synthetic clinic database read over JDBC, Great Expectations 1.25.0 | [docs/batch.md](docs/batch.md) |
| Stream | Debezium 3.7.1 CDC, Kafka 4.4.0 with Apicurio Registry 3.4.1, two PyFlink jobs on Flink 2.3.1 with event-time windows | [docs/stream.md](docs/stream.md) |
| Orchestration | Airflow 3.4.1, two DAGs with a GX gate each: `lake_batch` (the sample) and `multi_source` | [docs/orchestration.md](docs/orchestration.md) |
| Feature store | Feast 0.69.0, offline store on the lake, Valkey online store (pinned by digest), a consumer that pushes stream windows | [docs/feature-store.md](docs/feature-store.md) |
| Extensions | prediction drift view, training-set lineage in MLflow, Trivy image scan | [docs/extensions.md](docs/extensions.md) |
| GKE | Terraform, the Spark and Flink operators, the Airflow chart; the full set on GCS | [docs/gke-design.md](docs/gke-design.md) |
| Multi-source | the ISIC collections as six sources in one bronze table, a shared taxonomy with a gate, dedup across sources, gold with a versioned Parquet export, a data card per source; the full set ran on GKE | [docs/multi-source.md](docs/multi-source.md) |

## Quick start

Needs Docker with Compose v2, GNU make, Python 3.12 or newer, [uv](https://docs.astral.sh/uv/) and `setfacl` (Ubuntu package `acl`). The largest stage, the freshen demo, peaked at 3,720 MiB of container memory from a fresh clone. Run everything from the repository root.

```bash
make -C dataplatform env             # create dataplatform/.env and fill every empty credential (prints names only)
# set DP_DATA_DIR and DP_REPORTS_DIR in dataplatform/.env: two folders outside the repository
make -C dataplatform fetch-sample    # isic-cli as an isolated uv tool, then the sample (about 2.8 GB, resumable)
```

Then one command starts each stage and one stops it. Run them in this order the first time, because each stage reads what the earlier ones wrote; volumes are kept between stages.

| Stage | Start | Stop | Reads from earlier stages |
|---|---|---|---|
| Lake | `make -C dataplatform demo-lake` | `make -C dataplatform stop-lake` | nothing |
| Batch and GX | `make -C dataplatform demo-batch` | `make -C dataplatform stop-batch` | nothing (runs the bronze step itself) |
| Stream | `make -C dataplatform demo-stream` | `make -C dataplatform stop-stream` | nothing (seeds clinic-db itself) |
| Orchestration | `make -C dataplatform demo-orchestration` | `make -C dataplatform stop-orchestration` | gold, for `feast apply` |
| Feature store | `make -C dataplatform demo-features` | `make -C dataplatform stop-features` | gold |
| Freshen | `make -C dataplatform demo-freshen` | `make -C dataplatform stop-freshen` | the stream and feature store demos |
| Multi-source | `make -C dataplatform demo-multi-source` | `make -C dataplatform stop-multi-source` | the sample lake; once, `fetch-collections`, the snapshot metadata and the MILK10k folder ([multi-source.md](docs/multi-source.md#run-it)) |

The time and memory of each stage on a fresh clone are in [docs/README.md](docs/README.md#fresh-clone-run). `make -C dataplatform help` lists every target. All targets use the Compose project `milk10k-data`, so they never touch the main project's stack; `PROJECT=<name>` gives a separate set of containers and volumes.

## Evidence

| What | Where it is shown |
|---|---|
| Object storage: MinIO | [lake.md, Screenshots](docs/lake.md#screenshots): buckets, console, Iceberg folders |
| SQL engine: Trino | [lake.md, Screenshots](docs/lake.md#screenshots): three saved queries; [batch.md](docs/batch.md#screenshots): a gold query |
| Table format: Iceberg | [lake.md, Screenshots](docs/lake.md#screenshots): DDL and snapshot list; [partition-pruning.md](docs/partition-pruning.md) |
| Batch processing: Spark | [batch.md, Evidence](docs/batch.md#evidence): silver, gold, the JDBC join, [catalyst-joins.md](docs/catalyst-joins.md) |
| Messaging: Kafka | [stream.md, Screenshots](docs/stream.md#screenshots): CDC insert, update, delete, consumer lag, registry 409 |
| Stream processing with windows: Flink | [stream.md, Screenshots](docs/stream.md#screenshots): both jobs, watermarks, window output with `window_start` and `window_end` |
| Data validation: GX | [batch.md, Screenshots](docs/batch.md#screenshots): a passing and a failing report; [gx-results.md](docs/gx-results.md) |
| Orchestration: Airflow | [orchestration.md, Screenshots](docs/orchestration.md#screenshots): a green run and a run stopped by the GX gate |
| MinIO on GKE | [gke-sessions.md](docs/gke-sessions.md): `gke-pods.png` (MinIO with the other pods), `gke-spark-silver.png` (a Spark job on the MinIO sample lake) |
| Flink on GKE | [gke-sessions.md](docs/gke-sessions.md): `gke-flink-running.png`, `gke-window-output.png`, `gke-cdc-events.png`, `gke-kafka-lag.png` |
| Spark on GKE | [gke-sessions.md](docs/gke-sessions.md): `gke-spark-silver.png`, `gke-spark-full.png` |
| Airflow on GKE | [gke-sessions.md](docs/gke-sessions.md): `gke-airflow-dag-run.png` |
| More than 100 GB | [gke-sessions.md](docs/gke-sessions.md): `gke-lake-size.png` (114.16 GB), `gke-unpack-check.png`, `gke-spark-full.png` (bronze and silver on 581,002 images) |
| Several sources, one taxonomy | [multi-source.md](docs/multi-source.md): counts per source adding up to 581,002, the taxonomy gate stopping silver, dedup and shared lesions, the hand-labelled near-duplicate sample; [data cards](docs/data-cards/) |
| Multi-source on the full set (GKE) | [gke-sessions.md](docs/gke-sessions.md#session-8): dedup equal to the offline search (`s10-dedup-vs-offline.png`); sessions 9 and 10: statistics for all 581,002 images, gold and its export read back with every check passing |
| Cost and teardown | [gke-sessions.md](docs/gke-sessions.md): one row per session with its destroy and leftover check, the budget and the billed cost |

The feature store's evidence is in [feature-store.md](docs/feature-store.md#evidence), the extensions' in [extensions.md](docs/extensions.md#evidence).

## On GKE

One zonal GKE cluster ran MinIO, the Spark Operator, the Flink Kubernetes Operator and the Airflow chart. The full ISIC set reached a GCS bucket through Storage Transfer, and Spark wrote its bronze and silver tables there; the multi-source jobs then took the 581,002 images through statistics, dedup and gold, with a Parquet export read back. Terraform has two roots: `base` (buckets, registry, catalog disk) is kept, and `cluster` is created and destroyed in each session. Thirteen sessions used about 19.4 cluster-hours, each ended with `terraform destroy` and a clean leftover check. The cost was about USD 16.5 for the GKE sessions (estimate; billing to be confirmed), against a USD 100 budget: USD 9.35 billed plus about USD 7.1 estimated for the last nine sessions and their downloads ([cost log](docs/gke-sessions.md)).

![GKE deployment: the two Terraform roots, the cluster's namespaces and the buckets](docs/diagrams/gke-deployment.svg)

Design: [gke-design.md](docs/gke-design.md). Runbook: [gke-runbook.md](docs/gke-runbook.md). Sessions and cost: [gke-sessions.md](docs/gke-sessions.md).

## Tests

```bash
make -C dataplatform test           # host tests (uv environment dataplatform/.venv), no services
make -C dataplatform test-image     # all tests inside the Spark test image, Spark tests included
make -C dataplatform test-flink     # PyFlink unit tests in the Flink test image
make -C dataplatform test-dags      # DAG import and integrity tests in the Airflow test image
```

With a stage running: `stream-replay-test` (stream), `bronze-change-test` (batch), `test-feast` (feature store). The Jenkins job for this folder is [ci/Jenkinsfile](ci/Jenkinsfile).

## Layout

| Folder | What |
|---|---|
| `compose/` | the Compose file of the local stack and the drift demo's overlays |
| `ingest/`, `minio/`, `catalog-db/`, `trino/` | sample download and upload, MinIO setup, the Iceberg catalog schema, Trino config and saved queries |
| `spark/`, `quality/`, `reference/` | Spark jobs and image, GX suites and checkpoint runner, the diagnosis map |
| `clinic/`, `clinic-db/`, `connect/`, `kafka/`, `registry/`, `flink/` | the synthetic clinic seed and writer, its database, Debezium, Kafka, the registry and the PyFlink jobs |
| `airflow/` | the image and the `lake_batch` and `multi_source` DAGs |
| `feast/`, `feature_repo/`, `lineage/`, `events/` | the Feast image and repository, training-set lineage, the drift demo's API image, exporter and load generator |
| `deploy/`, `cloudbuild/` | GKE: Terraform roots, Kubernetes manifests, Helm values, session scripts; image builds |
| `ci/`, `tools/`, `tests/` | Jenkins job and scan ignore list, helper scripts, the tests of this folder |
| `docs/` | guides, design notes, measurements, [diagrams](docs/diagrams/README.md) and [screenshots](docs/images/README.md); index in [docs/README.md](docs/README.md) |

## Known limitations

- One stage at a time on a laptop; the stack is not sized for concurrent stages.
- The clinic database and its change stream are synthetic, generated around real image and lesion ids.
- On GKE, the full set went through bronze, silver, image statistics, dedup and gold with an export; the Airflow DAGs ran there on the sample, and the full-set jobs ran as Spark applications started by a script.
- The image scan fails on a CRITICAL finding with a fix; five such findings are accepted with a reason and an expiry (Derby and Netty in the Spark distribution, `pyarrow` in the Flink image). The enforced scan has run locally, not yet in Jenkins ([image-scan.md](docs/image-scan.md#fixes)).

Everything that is not done, with its reason: [docs/postponed.md](docs/postponed.md).

## Data, licence and attribution

The data are ISIC Archive images. They are never stored in or redistributed from this repository: `fetch-sample` writes them to `DP_DATA_DIR`, a folder outside it, and on GKE they stay in the project's own bucket. How the sample is fetched and what its manifest holds: [docs/lake.md](docs/lake.md#sample-download).

- Local sample: the ISIC 2018 Task 3 training package (10,015 dermoscopic images, about 2.8 GB; <https://challenge.isic-archive.com/data/>), CC-BY-NC, **non-commercial use only**.
- Full set on GKE: the whole ISIC Archive snapshot (581,002 images). Each image keeps its own licence (CC-0, CC-BY or CC-BY-NC) in the metadata; because part of it is CC-BY-NC, the whole set is used non-commercially.
- Cite the data as the challenge page requires: HAM10000 Dataset: (c) ViDIR Group, Department of Dermatology, Medical University of Vienna; MSK Dataset: (c) Anonymous. Full text and references: [docs/isic2018-citation.md](docs/isic2018-citation.md).

Licences per source of the multi-source tables, as counted in the [data cards](docs/data-cards/) from the licence of each image; statements and links in [docs/sources.md](docs/sources.md):

| Source | Licence of its images | Statement and link |
|---|---|---|
| ISIC Archive (all collections) | per image, CC-0, CC-BY or CC-BY-NC, kept in every row | [terms](https://www.isic-archive.com/terms-conditions) |
| HAM10000 | CC-BY-NC (11,720 images) | "CC BY-NC 4.0 license, attribution should be made by referencing the data descriptor manuscript" ([collection 212](https://api.isic-archive.com/api/v2/collections/?limit=100)) |
| MILK10k | CC-BY-NC (11,438 images) | CC BY-NC 4.0, attribution "MILK study team" ([challenge data](https://challenge.isic-archive.com/data/#milk10k)) |
| BCN20000 | CC-BY-NC (18,946 images) | the licence on each image in the snapshot; the dataset's own page could not be read |
| PAD-UFES-20 | CC-BY (2,298 images) | "CC BY 4.0" ([Mendeley release](https://data.mendeley.com/datasets/zr7vgbcyr2/1)) |
| ISIC 2024 (SLICE-3D) | CC-BY 188,812, CC-BY-NC 183,582, CC-0 28,665 | "CC-BY-NC" for the full set, "CC-BY" for the permissive subset ([challenge data](https://challenge.isic-archive.com/data/)) |
| Other ISIC collections | CC-BY 89,157, CC-0 24,152, CC-BY-NC 22,232 | per image ([terms](https://www.isic-archive.com/terms-conditions)) |

Because part of every mixed source is CC-BY-NC, the lake and its exports are used non-commercially; each exported image row keeps its licence.

## Configuration

`dataplatform/.env` holds every setting; `make -C dataplatform env` creates it from `.env.example`, which lists names only, and never changes a value that is set. Host ports have defaults in [docs/ports.md](docs/ports.md); set one only to resolve a clash. `dataplatform/.env` is ignored by git; never commit it.
