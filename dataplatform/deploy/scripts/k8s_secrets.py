"""Secrets and ConfigMaps of a GKE session from dataplatform/.env and repository files (docs/gke-design.md §4.7).

Each Secret gets only the named variables its consumer needs; the job account sets are those of the DAG's runner
(airflow/dags/dp_common/runner.py), so a task and its Secret cannot drift apart. The manifests are built in memory
and sent to `kubectl apply -f -` on stdin: no value is printed, passed on a command line or written to a file. Only
object names are printed. KUBECONFIG must point at the session's kubeconfig (under DP_DATA_DIR, never in the repo).

    python3 deploy/scripts/k8s_secrets.py            # apply
    python3 deploy/scripts/k8s_secrets.py --check    # only report missing variables (names)
    python3 deploy/scripts/k8s_secrets.py --names    # list namespace, kind, name and key names (no values)
"""

from __future__ import annotations

import argparse
import base64
import json
import subprocess
import sys
from pathlib import Path
from urllib.parse import quote

ROOT = Path(__file__).resolve().parents[2]
ENV_FILE = ROOT / ".env"
sys.path.insert(0, str(ROOT / "airflow" / "dags"))

from dp_common.runner import FEAST_SECRET_ENV, K8S_SECRETS, SECRET_ENV  # noqa: E402

REGISTRY = "us-central1-docker.pkg.dev/{project}/milk10k-data"
# The job images of the session: the tags pushed by Cloud Build (docs/gke-sessions.md). The manifests use the same.
IMAGES = {
    "DP_JOB_IMAGE": "spark:4.1.4-iceberg1.12.0-py3.12-91e6a1d",
    "DP_FEAST_IMAGE": "feast:0.69.0-py3.12-38f5fcb",
}
# The Flink image of the stream on GKE (FlinkDeployments, stream-check); not a scheduler setting, so not in IMAGES.
FLINK_IMAGE = "flink:2.3.1-py3.12-f1b62b8"
# The Spark image of the multi-source SparkApplications (deploy/k8s/batch/sources-*.yaml, which need its jobs); the
# Airflow runner keeps DP_JOB_IMAGE, so it is not in IMAGES either.
SOURCES_IMAGE = "spark:4.1.4-iceberg1.12.0-py3.12-59f19db"
# gold and its export (sources-gold*.yaml): every silver pair and the latest-build export. The other jobs keep
# SOURCES_IMAGE: the single image read of the statistics and hashes is validated locally only.
GOLD_IMAGE = "spark:4.1.4-iceberg1.12.0-py3.12-a577bb0"

# (namespace, Secret) -> {key in the Secret: variable in .env}
SECRETS: dict[tuple[str, str], dict[str, str]] = {
    ("lake", "minio-root"): {
        "MINIO_ROOT_USER": "MINIO_ROOT_USER",
        "MINIO_ROOT_PASSWORD": "MINIO_ROOT_PASSWORD",
        "LAKE_S3_ACCESS_KEY": "LAKE_S3_ACCESS_KEY",
        "LAKE_S3_SECRET_KEY": "LAKE_S3_SECRET_KEY",
    },
    ("lake", "catalog-db"): {
        "POSTGRES_USER": "CATALOG_DB_USER",
        "POSTGRES_PASSWORD": "CATALOG_DB_PASSWORD",
        "FEAST_REGISTRY_DB_USER": "FEAST_REGISTRY_DB_USER",
        "FEAST_REGISTRY_DB_PASSWORD": "FEAST_REGISTRY_DB_PASSWORD",
    },
    ("lake", "valkey"): {"VALKEY_PASSWORD": "VALKEY_PASSWORD"},
    ("stream", "clinic-db"): {
        "POSTGRES_USER": "CLINIC_DB_USER",
        "POSTGRES_PASSWORD": "CLINIC_DB_PASSWORD",
        "CLINIC_READER_USER": "CLINIC_READER_USER",
        "CLINIC_READER_PASSWORD": "CLINIC_READER_PASSWORD",
        "CLINIC_CDC_USER": "CLINIC_CDC_USER",
        "CLINIC_CDC_PASSWORD": "CLINIC_CDC_PASSWORD",
    },
    ("batch", K8S_SECRETS["lake"]): dict(SECRET_ENV),
    ("batch", K8S_SECRETS["feast"]): dict(FEAST_SECRET_ENV),
    # the Flink jobs' checkpoints in MinIO (bucket lakehouse, the lake user; Hadoop S3A reads these two variables)
    ("stream", "flink-s3"): {"AWS_ACCESS_KEY_ID": "LAKE_S3_ACCESS_KEY", "AWS_SECRET_ACCESS_KEY": "LAKE_S3_SECRET_KEY"},
    ("batch", "clinic-owner"): {"CLINIC_DB_USER": "CLINIC_DB_USER", "CLINIC_DB_PASSWORD": "CLINIC_DB_PASSWORD"},
    ("batch", "catalog-dump"): {"POSTGRES_USER": "CATALOG_DB_USER", "POSTGRES_PASSWORD": "CATALOG_DB_PASSWORD"},
    ("airflow", "airflow-db"): {"POSTGRES_USER": "AIRFLOW_DB_USER", "POSTGRES_PASSWORD": "AIRFLOW_DB_PASSWORD"},
    ("airflow", "airflow-fernet"): {"fernet-key": "AIRFLOW_FERNET_KEY"},
    ("airflow", "airflow-api-secret"): {"api-secret-key": "AIRFLOW_API_SECRET_KEY"},
    ("airflow", "airflow-jwt"): {"jwt-secret": "AIRFLOW_JWT_SECRET"},
}
# Variables of the two built Secrets (metadata connection, SimpleAuthManager password file) and the env ConfigMap.
BUILT_FROM = ["AIRFLOW_DB_USER", "AIRFLOW_DB_PASSWORD", "AIRFLOW_ADMIN_PASSWORD", "GKE_PROJECT"]
# ConfigMaps made from repository files: (namespace, name) -> files
CONFIGMAPS: dict[tuple[str, str], list[Path]] = {
    ("lake", "minio-init"): [ROOT / "minio" / "init.sh", ROOT / "minio" / "lake-policy.json"],
    ("lake", "catalog-db-initdb"): sorted((ROOT / "catalog-db" / "initdb").iterdir()),
    ("stream", "clinic-db-initdb"): sorted((ROOT / "clinic-db" / "initdb").iterdir()),
    ("batch", "clinic-seed"): [ROOT / "clinic" / "seed.py"],
    ("batch", "lake-checks"): [
        ROOT / "deploy" / "k8s" / "batch" / "checks" / "table_counts.py",
        ROOT / "deploy" / "k8s" / "batch" / "checks" / "lake_catalog_reset.sql",
    ],
    # session 4: the stream (docs/gke-runbook.md step 15)
    ("stream", "kafka-init"): [ROOT / "kafka" / "init.sh"],
    ("stream", "registry-init"): [ROOT / "registry" / "init.sh"],
    ("stream", "connect-cdc"): [ROOT / "connect" / "clinic-cdc.json"],
    ("stream", "stream-tools"): [ROOT / "flink" / "tools" / "tail.py", ROOT / "flink" / "tools" / "avro_wire.py"],
    ("stream", "stream-replay"): [
        ROOT / "flink" / "tests" / "replay_produce.py",
        ROOT / "flink" / "tests" / "replay_events.json",
    ],
    ("batch", "clinic-writer"): [ROOT / "clinic" / "writer.py", ROOT / "clinic" / "seed.py"],
}
AIRFLOW_DB_HOST = "airflow-db.airflow.svc.cluster.local:5432"


def read_env(path: Path = ENV_FILE) -> dict[str, str]:
    values = {}
    for line in path.read_text().splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            key, value = line.split("=", 1)
            values[key.strip()] = value.strip()
    return values


def needed(env: dict[str, str]) -> list[str]:
    """Names (never values) of the variables that are missing or empty."""
    names = {name for mapping in SECRETS.values() for name in mapping.values()} | set(BUILT_FROM)
    return sorted(name for name in names if not env.get(name))


def metadata_connection(env: dict[str, str]) -> str:
    user, password = quote(env["AIRFLOW_DB_USER"], safe=""), quote(env["AIRFLOW_DB_PASSWORD"], safe="")
    return f"postgresql://{user}:{password}@{AIRFLOW_DB_HOST}/airflow"


def dp_env(project: str) -> dict[str, str]:
    """The scheduler's GKE settings (runner.py): image tags and bucket names, which hold the project id."""
    registry = REGISTRY.format(project=project)
    values = {name: f"{registry}/{tag}" for name, tag in IMAGES.items()}
    values["DP_LANDING_BUCKET"] = f"{project}-dp-landing"
    values["DP_LAKE_BUCKET"] = f"{project}-dp-lake"
    return values


def _secret(namespace: str, name: str, data: dict[str, str]) -> dict:
    encoded = {key: base64.b64encode(value.encode()).decode() for key, value in data.items()}
    meta = {"name": name, "namespace": namespace}
    return {"apiVersion": "v1", "kind": "Secret", "type": "Opaque", "metadata": meta, "data": encoded}


def _configmap(namespace: str, name: str, data: dict[str, str]) -> dict:
    return {"apiVersion": "v1", "kind": "ConfigMap", "metadata": {"name": name, "namespace": namespace}, "data": data}


def manifests(env: dict[str, str]) -> list[dict]:
    items = [
        _secret(namespace, name, {key: env[variable] for key, variable in mapping.items()})
        for (namespace, name), mapping in SECRETS.items()
    ]
    items.append(_secret("airflow", "airflow-metadata", {"connection": metadata_connection(env)}))
    passwords = json.dumps({"admin": env["AIRFLOW_ADMIN_PASSWORD"]})
    items.append(_secret("airflow", "airflow-admin", {"passwords.json": passwords}))
    for (namespace, name), files in CONFIGMAPS.items():
        items.append(_configmap(namespace, name, {path.name: path.read_text() for path in files}))
    items.append(_configmap("airflow", "airflow-dp-env", dp_env(env["GKE_PROJECT"])))
    return items


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="only list missing variable names")
    mode.add_argument("--names", action="store_true", help="list objects and key names, no values")
    args = parser.parse_args(argv)
    env = read_env()
    missing = needed(env)
    if missing:
        print("missing in dataplatform/.env: " + ", ".join(missing), file=sys.stderr)
        return 1
    items = manifests(env)
    if args.check:
        secrets = sum(item["kind"] == "Secret" for item in items)
        print(f"{secrets} Secrets and {len(items) - secrets} ConfigMaps can be made")
        return 0
    if args.names:
        for item in items:
            meta = item["metadata"]
            print(f"{meta['namespace']}/{item['kind']}/{meta['name']}: {', '.join(sorted(item['data']))}")
        return 0
    document = json.dumps({"apiVersion": "v1", "kind": "List", "items": items})
    proc = subprocess.run(["kubectl", "apply", "-f", "-"], input=document, capture_output=True, text=True)
    sys.stdout.write(proc.stdout)  # "secret/<name> created": names only
    if proc.returncode != 0:
        print("kubectl apply failed (its message is not shown, it may quote a value)", file=sys.stderr)
    return proc.returncode


if __name__ == "__main__":
    sys.exit(main())
