# Training-set lineage

`make training-set` builds a training set from the lake and logs where it came from as an MLflow run. A content hash identifies the rows; the Iceberg snapshot ids identify the inputs. Design: [extensions-design.md §3](extensions-design.md#3-training-set-lineage-in-mlflow).

## Run it

Profile `features` up, gold built, and the main project's MLflow venv and store present (`make mlflow-import` at the repository root creates both):

```bash
make -C dataplatform up PROFILE=features
make -C dataplatform training-set          # build in the Feast image, then log the run to MLflow
make -C dataplatform training-set          # again: same snapshots, so the same hash
make -C dataplatform training-set-verify   # the last two runs: same snapshots must give the same hash
make -C dataplatform mlflow-fingerprint    # rows of the main project's experiments (all but the lineage one)
make -C dataplatform test-feast            # includes the changed-input test
make mlflow-ui                             # repository root: the runs under milk10k-training-set-lineage
make -C dataplatform down PROFILE=features
```

## What it does

1. **Build** (`feature_repo/jobs/training_set.py`, Feast image). It reads `lake.gold.image_labels` at its current snapshot (`VERSION AS OF`), with the columns `isic_id`, `event_timestamp`, `diagnosis_1` and `is_malignant`. Then it runs Feast's historical retrieval of the 25 features of `image_features` at each label's `event_timestamp`. The features table's snapshot is read before and after the retrieval; if it changed in between, the build fails.
2. **Hash** (`feature_repo/jobs/training_hash.py`). One sha256 over a canonical serialisation, format `ts-hash-v1`:
   - the header holds each column's name and type in output order;
   - rows are sorted by `isic_id` and `event_timestamp`; ties are ordered by the encoded row;
   - doubles are written as `float.hex()`, integers in decimal, booleans as 0/1, timestamps as microseconds since the epoch in UTC, and null as `\N`.

   Row order and partitioning do not change the hash; any value, row, column, column order or type does.
3. **Write.** The output goes to `DP_REPORTS_DIR/training_sets/` (outside the repository): `<hash>.parquet`, `<hash>.json` (the manifest) and `latest.json`. The manifest names files only, never a path.
4. **Log** (`lineage/log_to_mlflow.py`, on the host with the main project's MLflow 3.18.0 venv). It writes one run to the experiment `milk10k-training-set-lineage`, as rows in the tracking database only, with no artifacts:
   - tags: the content hash, the manifest's sha256, `iceberg.<table>.snapshot_id` and `committed_at` for both inputs, the git commit and whether the tree was clean, the Feast project, its version and the registry's last update;
   - params: row and column counts, each input's table, rows and last operation, and the feature view's name, entity, TTL, source table, its 25 feature names and the sha256 of its registered definition;
   - a dataset input `milk10k-training-set`, with the first 32 hex digits of the hash as its digest (MLflow allows 36 characters) and the 29-column schema;
   - `previous_run_id`, `same_hash_as_previous` and `same_snapshots_as_previous`.
5. **Guard.** Before logging, the store file is copied. A fingerprint of every other experiment is taken before and after: the experiment rows, their tags, runs, params, metrics, run tags, inputs and datasets. If the fingerprint changed, or the run was not recorded under the user `milk10k-data`, the copy is restored and the step fails.

## Results

| What | Result |
|---|---|
| Training set | 10,013 rows (one per label row), 29 columns: 4 from `gold.image_labels`, 25 from `image_features` |
| Inputs | `lake.gold.image_labels` snapshot 7499249805574319388 (10,013 rows), `lake.gold.image_features` snapshot 2161817003071090825 (13,304 rows) |
| Content hash | `15298ddd65e899c16d123325590c3624e6d29342277c55444a571b2a620464b7` in all three runs; the second and third runs logged `same_hash_as_previous: true` and `same_snapshots_as_previous: true` |
| Changed input (test) | 300 labels and their 401 feature rows copied to `lake.lineage_test`. Built twice: hash `b3dff7e549ae2c07…` both times. After one new version of one image (sharpness + 1, same event time, later `ingested_at`), the hash was `6584d1c6ec7c4f51…`; the features snapshot changed, the labels snapshot did not, and the row count stayed 300. Two separate runs of the test gave the same two hashes, although the copied tables had new snapshot ids each time |
| Main project's runs | before the first run and after each one: 2 experiments, 52 runs, fingerprint `3031dfbec1ecc151…`; the main project's own check (`make mlflow-import MLFLOW_ARGS=--check`): 52 runs, no home path, user name or file URI in the store |
| Time | about 22 s per `make training-set`, build and logging |
| Memory | the build container peaked at 1,373 MiB; swap rose by at most 126 MiB |

In its first version, the test built its view from `FeatureView.schema`, which Feast returns in a different order in each process. The column order, and so the hash, then changed between test runs, while staying the same within a run. The test now uses the declared order (`.features`), as the job does. The job's hash was the same in three separate runs.

The first two runs stored the login name as the run's user, because MLflow takes it from the system unless `mlflow.user` is set when the run is created. The main project's check found it. Those two rows were corrected in the lineage experiment only, with a copy of the store taken first; the fingerprint of the other experiments did not change. The logger now sets the user at creation and checks it after logging.

## Not built

- The pinned re-run (`training-set --as-of <run id>`, design §3.4), which would rebuild an old set through Iceberg time travel. Only the current snapshots are read.
- The Feast image still carries the job files from its last build. Compose mounts `feature_repo/` read-only over them, so the runs use the committed code; rebuilding the image would bake them in.
