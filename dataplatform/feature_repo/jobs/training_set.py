"""Build the training set and its lineage manifest (make training-set; docs/extensions-design.md §3).

Entity rows: lake.gold.image_labels read at its current Iceberg snapshot (VERSION AS OF). Features: Feast historical
retrieval of the feature view image_features (point in time at each label's event_timestamp, full feature names). The
features table's snapshot is read before and after the retrieval; a change in between fails the build. Writes
<out>/<hash>.parquet, <out>/<hash>.json (the manifest) and <out>/latest.json (a copy of the last manifest). The
manifest holds file names only, never a path. MLflow logging runs on the host (lineage/log_to_mlflow.py).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from datetime import UTC, datetime
from pathlib import Path

import _repo  # noqa: F401
import feast
import lake_env
import training_hash

LABELS = {"isic_id": "string", "event_timestamp": "timestamp", "diagnosis_1": "string", "is_malignant": "bool"}
FEAST_TYPES = {"Int32": "int", "Int64": "int", "Float32": "double", "Float64": "double", "String": "string",
               "Bool": "bool", "UnixTimestamp": "timestamp"}  # fmt: skip


def snapshot(catalog, table: str) -> dict:
    """The current snapshot of a lake table (name without the catalog prefix, e.g. gold.image_labels)."""
    current = catalog.load_table(table).current_snapshot()
    return {
        "table": f"lake.{table}",
        "snapshot_id": current.snapshot_id,
        "committed_at": datetime.fromtimestamp(current.timestamp_ms / 1000, UTC).isoformat(timespec="milliseconds"),
        "operation": str(current.summary.operation.value),
        "rows": int(current.summary.get("total-records", -1)),
    }


def view_info(store, view) -> dict:
    spec = view.to_proto().spec.SerializeToString(deterministic=True)
    return {
        "name": view.name,
        "features": [[f.name, str(f.dtype)] for f in view.features],
        "entities": list(view.entities),
        "ttl_seconds": int(view.ttl.total_seconds()) if view.ttl is not None else None,
        "source_table": view.batch_source.table,
        "spec_sha256": hashlib.sha256(spec).hexdigest(),
        "feast_project": store.project,
    }


def build(store, spark, catalog, labels_table: str = "gold.image_labels", view_name: str = "image_features"):
    """(frame, columns, manifest) of one training set."""
    view = store.get_feature_view(view_name)
    features_table = view.batch_source.table.removeprefix("lake.")
    labels_snap, before = snapshot(catalog, labels_table), snapshot(catalog, features_table)
    labels = spark.sql(f"SELECT {', '.join(LABELS)} FROM lake.{labels_table} "
                       f"VERSION AS OF {labels_snap['snapshot_id']}").toPandas()  # fmt: skip
    training = store.get_historical_features(
        entity_df=labels, features=[f"{view_name}:{f.name}" for f in view.features], full_feature_names=True
    ).to_df()
    after = snapshot(catalog, features_table)
    if after["snapshot_id"] != before["snapshot_id"]:
        raise RuntimeError(f"lake.{features_table} changed during the retrieval; run again")
    unknown = sorted({str(f.dtype) for f in view.features} - set(FEAST_TYPES))
    if unknown:
        raise ValueError(f"no hash type for Feast types {unknown}")
    columns = [*LABELS.items(), *((f"{view_name}__{f.name}", FEAST_TYPES[str(f.dtype)]) for f in view.features)]
    frame = training[[name for name, _ in columns]].reset_index(drop=True)
    digest = training_hash.content_hash(frame, columns)
    manifest = {
        "hash_format": training_hash.VERSION,
        "content_sha256": digest,
        "rows": len(frame),
        "columns": [[name, kind] for name, kind in columns],
        "inputs": {"labels": labels_snap, "features": after},
        "feature_views": [view_info(store, view)],
        "retrieval": {"entity_timestamp_column": "event_timestamp", "full_feature_names": True},
        "feast_version": feast.__version__,
        "registry_last_updated": store.registry.proto().last_updated.ToDatetime().replace(tzinfo=UTC).isoformat(),
        "built_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "data_file": f"{digest}.parquet",
    }
    return frame, columns, manifest


def main(argv: list[str] | None = None) -> int:
    from feast.infra.offline_stores.contrib.spark_offline_store.spark import (
        get_spark_session_or_start_new_with_repoconfig,
    )

    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, default=Path("/out"))
    args = parser.parse_args(argv)
    store = lake_env.store()
    spark = get_spark_session_or_start_new_with_repoconfig(store.config.offline_store)
    spark.sparkContext.setLogLevel("ERROR")
    frame, _, manifest = build(store, spark, lake_env.catalog())
    digest = manifest["content_sha256"]
    frame.to_parquet(args.out / manifest["data_file"], index=False)
    text = json.dumps(manifest, indent=2) + "\n"
    (args.out / f"{digest}.json").write_text(text)
    (args.out / "latest.json").write_text(text)
    inputs = manifest["inputs"]
    print(f"training set: {manifest['rows']} rows, {len(manifest['columns'])} columns; content sha256 {digest}")
    print(f"labels {inputs['labels']['table']} snapshot {inputs['labels']['snapshot_id']};"
          f" features {inputs['features']['table']} snapshot {inputs['features']['snapshot_id']}")  # fmt: skip
    return 0


if __name__ == "__main__":
    sys.exit(main())
