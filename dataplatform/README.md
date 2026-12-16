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
make -C dataplatform config                # validate the Compose file (starts nothing)
make -C dataplatform up PROFILE=lake       # start the services of one profile
make -C dataplatform status                # show the project's containers
make -C dataplatform down PROFILE=lake     # stop and remove them (volumes are kept)
```

All targets use the Compose project name `milk10k-data`, so they never touch the phase 1 stack (`milk10k`). `PROFILE` must be one of the names above. Settings come from `dataplatform/.env`, created from `dataplatform/.env.example`; host ports are in [docs/ports.md](docs/ports.md).

No profile has services yet: they are added with their stage.

## Data

The data are ISIC Archive images. They are never stored in this repository: scripts write them to a folder outside it, set by `DP_DATA_DIR` in `dataplatform/.env`.

Licences differ per dataset and are kept per record in the manifest. Use is non-commercial only, with attribution.

## Configuration

Copy `dataplatform/.env.example` to `dataplatform/.env` and set the values. The example lists variable names only. `dataplatform/.env` is ignored by git; never commit it.
