# Data platform (phase 2)

Skin-lesion data platform that feeds the MILK10k model: object storage and lakehouse tables, batch and stream processing, orchestration and a feature store. Everything of phase 2 lives in this folder; the phase 1 API, tests and CI are not touched.

Work in progress: the folders below are placeholders that fill up stage by stage.

## Layout

| Folder | Purpose |
|---|---|
| `compose/` | Compose file of the local stack (project name `milk10k-data`) |
| `ingest/` | Download and manifest scripts for the sample data |
| `spark/`, `flink/` | Batch and stream jobs |
| `airflow/dags/` | Orchestration DAGs |
| `quality/` | Data validation suites |
| `feature_repo/` | Feature store definitions |
| `deploy/` | Cloud deployment (Helm values, Terraform) |
| `docs/` | Documentation; `docs/ports.md` lists the host ports |
| `tests/` | Phase 2 tests (kept apart from the phase 1 `tests/` folder) |

## Running the local stack

One stage stack runs at a time (laptop memory). Each stage is a Compose profile:

| Profile | Stage |
|---|---|
| `lake` | object storage, table catalog, SQL engine |
| `batch` | batch processing and its sources |
| `stream` | change data capture, Kafka, stream processing |
| `orchestration` | Airflow |
| `features` | feature store and its online store |

From the repository root:

```bash
make -C dataplatform help                  # list the targets
make -C dataplatform config                # validate the Compose file (starts nothing, prints no secrets)
make -C dataplatform up PROFILE=lake       # start the services of one profile
make -C dataplatform status                # show the project's containers
make -C dataplatform down PROFILE=lake     # stop and remove them (volumes are kept)
```

All targets use the Compose project name `milk10k-data`, so they never touch the phase 1 stack (`milk10k`). `PROFILE` must be one of the names above. Settings come from `dataplatform/.env`, created from `dataplatform/.env.example`; host ports are in [docs/ports.md](docs/ports.md).

Profile `lake` has its services (MinIO, the Iceberg catalog database, Trino; Spark jobs run on demand); the other profiles get theirs with their stage, and `up` starts nothing for them yet. Design: [docs/lake-design.md](docs/lake-design.md); versions: [docs/versions.md](docs/versions.md).

## Data

The data are ISIC Archive images. They are never stored in this repository: the script writes them to a folder outside it, set by `DP_DATA_DIR` in `dataplatform/.env`.

Local sample: the ISIC 2018 Task 3 training package (10,015 dermoscopic images, about 2.8 GB; <https://challenge.isic-archive.com/data/>). Licence per image is CC-BY-NC: non-commercial use only, with the attribution in [docs/isic2018-citation.md](docs/isic2018-citation.md).

```bash
# per-image licence and attribution come from the ISIC Archive API through its official CLI,
# installed as an isolated tool (needs Python 3.12 or newer; the extra pin is needed because
# the CLI does not pin one of its dependencies and the newest release breaks it)
uv tool install isic-cli==12.8.0 --with retryable-requests==0.1.2

python3 dataplatform/ingest/fetch_isic_sample.py
```

The script is resumable and idempotent: it resumes an interrupted download, skips files whose sha256 already matches, and rewrites the manifest. It writes, under `$DP_DATA_DIR/isic2018_task3_train/`: the zip, `images/`, `manifest.csv` (object_key, bytes, sha256, source_dataset, source_package_url, licence, licence_level, attribution, isic_id, patient_id, lesion_id) and `manifest.meta.json` (package URL and sha256, metadata source). Unit tests: `serving/.venv/bin/python -m pytest dataplatform/tests`.

## Data licence and attribution

- The ISIC 2018 images are licensed CC-BY-NC: **non-commercial use only**.
- The images are never redistributed and never committed to this repository.
- Source: the ISIC Archive and the ISIC 2018 challenge (<https://challenge.isic-archive.com/data/>). Wherever the data are shown or described, cite them as the challenge page requires: HAM10000 Dataset: (c) ViDIR Group, Department of Dermatology, Medical University of Vienna; MSK Dataset: (c) Anonymous. Full text and references: [docs/isic2018-citation.md](docs/isic2018-citation.md).

## Configuration

Copy `dataplatform/.env.example` to `dataplatform/.env` and set the values. The example lists variable names only. `dataplatform/.env` is ignored by git; never commit it.
