# Docs

## Run guides

One per local stage, in the order the stages build on each other. Each starts with `make -C dataplatform demo-<stage>` and stops with `stop-<stage>`.

| Guide | Stage |
|---|---|
| [lake.md](lake.md) | MinIO, Iceberg and Trino: raw images and bronze tables |
| [batch.md](batch.md) | Spark, the synthetic clinic database and GX: silver and gold |
| [stream.md](stream.md) | Debezium, Kafka and Flink: change events and event-time windows |
| [orchestration.md](orchestration.md) | Airflow: the batch path as one DAG with a GX gate |
| [feature-store.md](feature-store.md) | Feast and Valkey, and the freshen demo (stream windows to both stores) |
| [extensions.md](extensions.md) | drift view, training-set lineage, image scan |
| [multi-source.md](multi-source.md) | ISIC collections as sources: adapters, taxonomy gate, dedup, pairs, source features, [data cards](data-cards/) |

## Design notes

| File | Topic |
|---|---|
| [lake-design.md](lake-design.md) | buckets, catalog, table convention, ingest |
| [batch-design.md](batch-design.md) | silver and gold, the clinic database, GX suites |
| [stream-design.md](stream-design.md) | CDC, topics, the registry, the two Flink jobs, lateness |
| [orchestration-design.md](orchestration-design.md) | the DAG, the Docker API proxy, the Jenkins job |
| [feature-store-design.md](feature-store-design.md) | Feast registry, offline and online stores, the freshen consumer |
| [extensions-design.md](extensions-design.md) | the three extensions and their limits on the main project |
| [data-plan.md](data-plan.md) | how the full set above 100 GB reaches the lake |
| [gke-design.md](gke-design.md) | the GKE cluster, Terraform roots, operators and costs |
| [sources.md](sources.md) | the data sources, their terms and the decision for each |
| [multi-source-design.md](multi-source-design.md) | adapters per source, shared taxonomy, dedup, pairs, source features |

## Cloud sessions

| File | Topic |
|---|---|
| [gke-runbook.md](gke-runbook.md) | step by step: the kept resources, images, transfer and each session |
| [gke-sessions.md](gke-sessions.md) | cost log: one row per session, Billing actuals, screenshots |

## Measurements and references

| File | Topic |
|---|---|
| [partition-pruning.md](partition-pruning.md) | Iceberg partition pruning, measured |
| [catalyst-joins.md](catalyst-joins.md) | join plans and timings with and without a broadcast join |
| [gx-results.md](gx-results.md) | the last passing and failing GX runs |
| [drift-view.md](drift-view.md) | drift view: run and results |
| [training-set-lineage.md](training-set-lineage.md) | training-set lineage: run and results |
| [image-scan.md](image-scan.md) | Trivy scan: policy and results |
| [versions.md](versions.md) | pinned versions and digests |
| [ports.md](ports.md) | host ports |
| [isic2018-citation.md](isic2018-citation.md) | how to cite the ISIC data |
| [postponed.md](postponed.md) | what is not done yet, with reasons |
| [finish-plan.md](finish-plan.md) | working plan for this documentation pass |

Diagrams: [diagrams/README.md](diagrams/README.md). Screenshots: [images/README.md](images/README.md).

## Fresh-clone run

How each stage behaves from a fresh clone: the branch was cloned into a folder outside the repository and run with `PROJECT=milk10k-fresh`, so it had its own containers, networks and volumes. The stages ran one at a time, in the order of the quick start. The sample was already on disk (`fetch-sample` only checked it) and the Docker image cache was shared, so a first image build on a new machine takes longer than shown. Peak memory is the largest sum over the project's containers in one `docker stats` sample, taken every 5 s during the demo command (`tools/sample_stats.py`).

| Stage | Command | Time | Peak memory | Result |
|---|---|---:|---:|---|
| Setup | `env`, then `fetch-sample` | 1 s, 13 s | | `.env` with every credential and both folders; sample complete |
| Lake | `demo-lake` | 80 s | 2,056 MiB | job image of the commit built, bronze written, saved query answered |
| Batch and GX | `demo-batch` | 292 s | 2,846 MiB | 10,013 silver images; `gx` passed; `gx-fail` failed as expected (exit 1) |
| Stream | `demo-stream` | 180 s | 2,888 MiB | connector RUNNING; both jobs RUNNING; first new windows 95 s after the jobs started |
| Orchestration | `demo-orchestration` | 563 s | 3,377 MiB | two normal `lake_batch` runs succeeded (the triggered one and the daily one); the fault-demo run failed |
| Feature store | `demo-features` | 75 s | 776 MiB | registry, `feast apply`, materialise, three online lookups |
| Freshen | `demo-freshen` | 441 s | 3,720 MiB | commit to online 102.7, 120.5 and 128.6 s; offline checks 3 of 3 |

A later re-run of `demo-orchestration` in a new clone (589 s, after `demo-batch`) includes `airflow-fault-check`, which fails the demo unless the fault run stopped at the gate. It printed: the six tasks before the gate success, `gx_gate` failed, `gold`, `feast_materialize` and `snapshot_report` upstream_failed, `drop_faults` (the clean-up of the faulty copy) success. Given the normal run's states, the check fails. In the same clone `flink-metrics` showed real counts while `demo-stream` was up (for example 223 records in and 216 out at the source of the Table API job).

Each `stop-<stage>` took 1 to 34 s and left no container of the project behind. The lake's peak memory is from a second `demo-lake` on the same volumes (59 s), because the first sample file was overwritten.

Every other command the guides keep was re-run in the same clone: 70 while their stage was up, then the host tests and the image scan with no stack. Three failed and were fixed: `queries` also ran the gold queries before the batch stage had built gold; the demo target test imported `yaml`, which the Spark test image lacks; the lake point-in-time test in `test-feast` found no lesion with two gold versions, because the clinic data had been reseeded before the orchestration demo. The first two passed on a re-run in the clone; `test-feast` passed (15 tests) on the main stack, whose gold has several versions per lesion. Not re-run here: the drift view and the training-set lineage, which need the main project's stack ([drift-view.md](drift-view.md), [training-set-lineage.md](training-set-lineage.md)).
