"""Log a training-set manifest as an MLflow run in the main project's store (make training-set; design §3.2).

Runs on the host with the main project's MLflow venv (artifacts/mlflow/.venv, mlflow 3.18.0; `make mlflow-import`
at the repository root creates it); the data platform's lock does not gain MLflow. Writes only to the experiment
milk10k-training-set-lineage: tags, params and a dataset input, all rows in the tracking database, no artifacts.

Copy-and-check guard: the store file is copied first; a fingerprint (row count and sha256) of every other
experiment's rows (experiment, its tags, runs, params, metrics, tags, inputs, datasets) is taken before and after
logging. If they differ, the copy is restored and the step fails. --verify compares the last two runs instead.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

# Before MLflow is imported, as in the main project's scripts/mlflow_import.py: no telemetry, no hint line (it prints
# the install path), and the artifact root an MLflow server sets, so no <cwd>/mlruns path is stored.
os.environ["MLFLOW_DISABLE_TELEMETRY"] = "true"
os.environ["DO_NOT_TRACK"] = "true"
os.environ["MLFLOW_DISABLE_AGENT_HINT"] = "1"
os.environ["_MLFLOW_SERVER_ARTIFACT_ROOT"] = "mlflow-artifacts:/"

EXPERIMENT = "milk10k-training-set-lineage"
RUN_USER = "milk10k-data"
DATASET = "milk10k-training-set"
MLFLOW_TYPES = {"string": "string", "int": "long", "double": "double", "bool": "boolean", "timestamp": "datetime"}
PER_RUN = ("params", "metrics", "latest_metrics", "tags")


def fingerprint(store: Path, skip_experiment: str = EXPERIMENT) -> tuple[int, int, str]:
    """(experiments, runs, sha256) over every experiment but `skip_experiment`, read-only."""
    conn = sqlite3.connect(f"file:{store}?mode=ro", uri=True)
    try:
        ids = [r[0] for r in conn.execute("SELECT experiment_id FROM experiments WHERE name != ? ORDER BY 1",
                                          (skip_experiment,))]  # fmt: skip
        digest, n_runs = hashlib.sha256(), 0
        marks = ",".join("?" * len(ids))

        def add(sql: str, args) -> list:
            found = conn.execute(sql, args).fetchall()
            digest.update(repr(found).encode())
            return found

        add(f"SELECT * FROM experiments WHERE experiment_id IN ({marks}) ORDER BY experiment_id", ids)
        add(f"SELECT * FROM experiment_tags WHERE experiment_id IN ({marks}) ORDER BY experiment_id, key", ids)
        runs = add(f"SELECT * FROM runs WHERE experiment_id IN ({marks}) ORDER BY run_uuid", ids)
        uuids = [r[0] for r in conn.execute(f"SELECT run_uuid FROM runs WHERE experiment_id IN ({marks})", ids)]
        n_runs = len(runs)
        run_marks = ",".join("?" * len(uuids))
        for table in PER_RUN:
            add(f"SELECT * FROM {table} WHERE run_uuid IN ({run_marks}) ORDER BY 1, 2, 3", uuids)
        add(f"SELECT * FROM inputs WHERE destination_id IN ({run_marks}) ORDER BY input_uuid", uuids)
        add(f"SELECT * FROM datasets WHERE experiment_id IN ({marks}) ORDER BY dataset_uuid", ids)
        return len(ids), n_runs, digest.hexdigest()
    finally:
        conn.close()


def git_state() -> tuple[str, bool]:
    root = Path(__file__).resolve().parents[2]
    commit = subprocess.run(["git", "-C", str(root), "rev-parse", "HEAD"], capture_output=True, text=True)
    status = subprocess.run(["git", "-C", str(root), "status", "--porcelain"], capture_output=True, text=True)
    return commit.stdout.strip() or "unknown", status.returncode == 0 and not status.stdout.strip()


def snapshots(manifest: dict) -> dict[str, int]:
    return {v["table"]: v["snapshot_id"] for v in manifest["inputs"].values()}


def run_fields(manifest: dict, manifest_sha: str, commit: str, clean: bool) -> tuple[dict, dict]:
    """(tags, params) of one run, from the manifest."""
    view = manifest["feature_views"][0]
    tags = {
        "content_sha256": manifest["content_sha256"],
        "hash_format": manifest["hash_format"],
        "manifest_sha256": manifest_sha,
        "git.commit": commit,
        "git.clean": str(clean).lower(),
        "feast.project": view["feast_project"],
        "feast.version": manifest["feast_version"],
        "feast.registry_last_updated": manifest["registry_last_updated"],
    }
    params = {
        "rows": manifest["rows"],
        "columns": len(manifest["columns"]),
        "entity_timestamp_column": manifest["retrieval"]["entity_timestamp_column"],
        "full_feature_names": manifest["retrieval"]["full_feature_names"],
        "data_file": manifest["data_file"],
    }
    for role, snap in manifest["inputs"].items():
        tags[f"iceberg.{snap['table']}.snapshot_id"] = str(snap["snapshot_id"])
        tags[f"iceberg.{snap['table']}.committed_at"] = snap["committed_at"]
        params[f"{role}.table"] = snap["table"]
        params[f"{role}.rows"] = snap["rows"]
        params[f"{role}.operation"] = snap["operation"]
    params.update({
        "feature_view": view["name"],
        "feature_view.entities": ",".join(view["entities"]),
        "feature_view.ttl_seconds": view["ttl_seconds"],
        "feature_view.source": view["source_table"],
        "feature_view.n_features": len(view["features"]),
        "feature_view.features": ",".join(name for name, _ in view["features"]),
        "feature_view.spec_sha256": view["spec_sha256"],
    })  # fmt: skip
    return tags, params


def log(store: Path, manifest_path: Path) -> int:
    import mlflow
    from mlflow.data.code_dataset_source import CodeDatasetSource
    from mlflow.data.meta_dataset import MetaDataset
    from mlflow.types.schema import ColSpec, Schema

    text = manifest_path.read_text()
    manifest, manifest_sha = json.loads(text), hashlib.sha256(text.encode()).hexdigest()
    backup = store.with_name(store.name + ".before-lineage")
    shutil.copy2(store, backup)
    before = fingerprint(store)
    commit, clean = git_state()
    tags, params = run_fields(manifest, manifest_sha, commit, clean)

    mlflow.set_tracking_uri(f"sqlite:///{store}")
    client = mlflow.MlflowClient()
    experiment = client.get_experiment_by_name(EXPERIMENT)
    experiment_id = experiment.experiment_id if experiment else client.create_experiment(EXPERIMENT)
    previous = client.search_runs([experiment_id], order_by=["attributes.start_time DESC"], max_results=1)
    if previous:
        prev = previous[0].data.tags
        prev_snaps = {k: v for k, v in prev.items() if k.endswith(".snapshot_id")}
        tags["previous_run_id"] = previous[0].info.run_id
        tags["same_hash_as_previous"] = str(prev.get("content_sha256") == tags["content_sha256"]).lower()
        tags["same_snapshots_as_previous"] = str(prev_snaps == {k: v for k, v in tags.items()
                                                                if k.endswith(".snapshot_id")}).lower()  # fmt: skip
    source = CodeDatasetSource(tags={"labels": params["labels.table"], "feature_view": params["feature_view"],
                                     "content_sha256": tags["content_sha256"]})  # fmt: skip
    schema = Schema([ColSpec(MLFLOW_TYPES[kind], name) for name, kind in manifest["columns"]])
    # MLflow's dataset digest holds at most 36 characters: the first 32 hex digits; the full hash is a tag.
    dataset = MetaDataset(source=source, name=DATASET, digest=tags["content_sha256"][:32], schema=schema)
    # The run user and source are set when the run is created (as scripts/mlflow_import.py does): otherwise MLflow
    # stores the login name as the run's user.
    created = {"mlflow.user": RUN_USER, "mlflow.source.name": "dataplatform/lineage/log_to_mlflow.py",
               "mlflow.source.type": "LOCAL"}  # fmt: skip
    name = f"training-set-{tags['content_sha256'][:12]}"
    with mlflow.start_run(experiment_id=experiment_id, run_name=name, tags=created) as run:
        mlflow.set_tags(tags)
        mlflow.log_params(params)
        mlflow.log_metric("rows", manifest["rows"])
        mlflow.log_input(dataset, context="training")

    after = fingerprint(store)
    user = client.get_run(run.info.run_id).info.user_id
    if after != before or user != RUN_USER:
        shutil.copy2(backup, store)
        print(
            f"other experiments changed ({before} -> {after}) or run user {user!r}: store restored from the copy",
            file=sys.stderr,
        )
        return 1
    backup.unlink()
    print(f"logged run {run.info.run_id} in {EXPERIMENT}: content sha256 {tags['content_sha256']}")
    for key in ("previous_run_id", "same_hash_as_previous", "same_snapshots_as_previous"):
        if key in tags:
            print(f"  {key}: {tags[key]}")
    print(f"other experiments unchanged: {before[0]} experiments, {before[1]} runs, sha256 {before[2][:16]}")
    return 0


def verify(store: Path) -> int:
    import mlflow

    mlflow.set_tracking_uri(f"sqlite:///{store}")
    client = mlflow.MlflowClient()
    experiment = client.get_experiment_by_name(EXPERIMENT)
    runs = client.search_runs([experiment.experiment_id], order_by=["attributes.start_time DESC"], max_results=2) \
        if experiment else []  # fmt: skip
    if len(runs) < 2:
        print("fewer than two lineage runs: run make training-set twice", file=sys.stderr)
        return 1
    last, before = runs[0].data.tags, runs[1].data.tags
    same_hash = last["content_sha256"] == before["content_sha256"]
    same_snaps = {k: v for k, v in last.items() if k.endswith(".snapshot_id")} == {
        k: v for k, v in before.items() if k.endswith(".snapshot_id")
    }
    print(f"last two runs {runs[1].info.run_id[:8]} -> {runs[0].info.run_id[:8]}: same content hash {same_hash},"
          f" same snapshots {same_snaps}")  # fmt: skip
    if same_snaps and not same_hash:
        print("the same snapshots gave a different hash: the build is not reproducible", file=sys.stderr)
        return 1
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--store", type=Path, required=True)
    parser.add_argument("--manifest", type=Path)
    parser.add_argument("--verify", action="store_true")
    parser.add_argument("--fingerprint", action="store_true", help="print the other experiments' fingerprint")
    args = parser.parse_args(argv)
    if not args.store.is_file():
        print("no MLflow store: run make mlflow-import at the repository root first", file=sys.stderr)
        return 2
    if args.fingerprint:
        n_exp, n_runs, digest = fingerprint(args.store)
        print(f"other experiments: {n_exp} experiments, {n_runs} runs, sha256 {digest}")
        return 0
    if args.verify:
        return verify(args.store)
    if args.manifest is None:
        parser.error("--manifest is needed")
    return log(args.store, args.manifest)


if __name__ == "__main__":
    sys.exit(main())
