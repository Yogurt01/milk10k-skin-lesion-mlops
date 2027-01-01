# Extensions: drift view, training-set lineage, image scan

Three additions that connect the platform to the main project's model service.

- **Drift view.** The API's prediction events (flag `PREDICTION_EVENTS`, off by default) go through Kafka and a Flink job to a Grafana dashboard: the predicted class distribution per window and its PSI against the model's out-of-fold predictions. Run and results: [drift-view.md](drift-view.md).
- **Training-set lineage.** A training set built from gold labels and Feast features; its Iceberg snapshots, the feature view and a content hash go to a new MLflow experiment in the main project's store. Run and results: [training-set-lineage.md](training-set-lineage.md).
- **Image scan.** Trivy on the images this folder builds and on the pinned third-party images, in Jenkins and by hand; a CRITICAL finding with a fix fails it unless the ignore file accepts it with a reason. Run, policy and results: [image-scan.md](image-scan.md).

Design: [extensions-design.md](extensions-design.md). These are add-ons, not stages: they have no `demo-` target, and the drift view needs the main project's API and monitoring stack.

```bash
make -C dataplatform scan-images    # no stack needed; report only, SCAN_FAIL_ON=critical to enforce
```

## Changes in the main project

Everything else of the data platform lives in `dataplatform/`. Outside it, only these changed:

- the API's opt-in prediction-event publisher behind the flag `PREDICTION_EVENTS` (off by default): `events.py`, a few lines in `settings.py` and `api.py`, an optional `events` extra in `serving/pyproject.toml`, the flag's variables (empty) in `.env.example`, one paragraph in `serving/README.md`, and its test;
- one Prometheus scrape job and one Grafana dashboard for the drift view;
- the repository check, which now also covers `dataplatform/docs/diagrams/`, and one line in `.gitignore`.

## Evidence

| Item | Evidence |
|---|---|
| Image scan | Trivy 0.77.0 by digest, signature checked once. Baseline of the five images built or pinned first: CRITICAL 4 / 2 / 4 / 6 / 0 and HIGH 104 / 11 / 101 / 249 / 0 for Spark, Flink, Feast, Airflow and MinIO; 7 fixable CRITICAL findings would block under `SCAN_FAIL_ON=critical`. Screenshot: [ext-trivy-summary.png](images/ext-trivy-summary.png). Largest Trivy container 322 MiB (limit 1 GiB). Debezium, Kafka and Apicurio were added later ([image-scan.md](image-scan.md)). Jenkins build 2 of `milk10k-phase2` ran the stage on all eight images, report-only; the 11 fixable CRITICAL findings in the images built here were then fixed or accepted with a reason, and a local run with `SCAN_FAIL_ON=critical` passed ([image-scan.md](image-scan.md#fixes)) |
| Lineage | 10,013 rows, 29 columns; content hash `15298ddd65e8…` in three runs at the same snapshots; changed-input test: a different hash after one new feature version; the main project's 2 experiments and 52 runs unchanged (fingerprint before and after) Screenshots: [ext-mlflow-lineage.png](images/ext-mlflow-lineage.png), [ext-mlflow-lineage-params.png](images/ext-mlflow-lineage-params.png). |
| Drift, flag off | in-process comparison before and after the change: `/predict` bodies, status codes, header names and the 27 `/metrics` series identical; `make test-all` with the 479-lesion parity test passed |
| Drift, flag on | 1,202 requests, 0 events dropped. PSI per 5-minute window: 0.18-0.30 with MILK10k test lesions, 2.19-2.27 with HAM10000 images. The MILK10k level matches the stored test predictions (0.239) Screenshot: [ext-drift-dashboard.png](images/ext-drift-dashboard.png). |
| Memory | drift demo: all containers 4,094 MiB in the largest sample (API 2,099 MiB); swap +147 MiB. Lineage build: 1,373 MiB |

## Screenshots

| What it shows | File |
|---|---|
| Trivy summary of the five images (the saved table; this run reused the cached database, so 0-2 s per image) | [ext-trivy-summary.png](images/ext-trivy-summary.png) |
| MLflow lineage run: snapshot ids, content hash, dataset `milk10k-training-set` | [ext-mlflow-lineage.png](images/ext-mlflow-lineage.png) |
| MLflow lineage run: the `image_features` view parameters | [ext-mlflow-lineage-params.png](images/ext-mlflow-lineage-params.png) |
| Drift dashboard over both phases: class shares, PSI crossing the 0.5 line at the switch to HAM10000. The short 0 before the first window came from the first exporter version, since fixed | [ext-drift-dashboard.png](images/ext-drift-dashboard.png) |

