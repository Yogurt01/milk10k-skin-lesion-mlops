"""Secrets and ConfigMaps of a GKE session from dataplatform/.env (docs/gke-design.md §4.7).

Each Secret gets only the named variables its consumer needs. The manifests are built in memory and sent to
`kubectl apply -f -` on stdin: no value is printed, passed on a command line or written to a file. Only object
names are printed. KUBECONFIG must point at the session's kubeconfig (under DP_DATA_DIR, never in the repository).

    python3 deploy/scripts/k8s_secrets.py            # apply
    python3 deploy/scripts/k8s_secrets.py --check    # only report which variables are missing (names)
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

# (namespace, Secret) -> {key in the Secret: variable in .env}
SECRETS: dict[tuple[str, str], dict[str, str]] = {
    ("lake", "minio-root"): {
        "MINIO_ROOT_USER": "MINIO_ROOT_USER",
        "MINIO_ROOT_PASSWORD": "MINIO_ROOT_PASSWORD",
        "LAKE_S3_ACCESS_KEY": "LAKE_S3_ACCESS_KEY",
        "LAKE_S3_SECRET_KEY": "LAKE_S3_SECRET_KEY",
    },
    ("batch", "lake-job-credentials"): {
        "AWS_ACCESS_KEY_ID": "LAKE_S3_ACCESS_KEY",
        "AWS_SECRET_ACCESS_KEY": "LAKE_S3_SECRET_KEY",
    },
    ("airflow", "airflow-db"): {"POSTGRES_USER": "AIRFLOW_DB_USER", "POSTGRES_PASSWORD": "AIRFLOW_DB_PASSWORD"},
    ("airflow", "airflow-fernet"): {"fernet-key": "AIRFLOW_FERNET_KEY"},
    ("airflow", "airflow-api-secret"): {"api-secret-key": "AIRFLOW_API_SECRET_KEY"},
    ("airflow", "airflow-jwt"): {"jwt-secret": "AIRFLOW_JWT_SECRET"},
}
# ConfigMaps made from files of the repository: (namespace, name) -> files
CONFIGMAPS: dict[tuple[str, str], list[Path]] = {
    ("lake", "minio-init"): [ROOT / "minio" / "init.sh", ROOT / "minio" / "lake-policy.json"],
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
    names = {name for mapping in SECRETS.values() for name in mapping.values()}
    return sorted(name for name in names if not env.get(name))


def metadata_connection(env: dict[str, str]) -> str:
    user, password = quote(env["AIRFLOW_DB_USER"], safe=""), quote(env["AIRFLOW_DB_PASSWORD"], safe="")
    return f"postgresql://{user}:{password}@{AIRFLOW_DB_HOST}/airflow"


def manifests(env: dict[str, str]) -> list[dict]:
    def b64(text: str) -> str:
        return base64.b64encode(text.encode()).decode()

    items = [
        {
            "apiVersion": "v1",
            "kind": "Secret",
            "type": "Opaque",
            "metadata": {"name": name, "namespace": namespace},
            "data": {key: b64(env[variable]) for key, variable in mapping.items()},
        }
        for (namespace, name), mapping in SECRETS.items()
    ]
    items.append(
        {
            "apiVersion": "v1",
            "kind": "Secret",
            "type": "Opaque",
            "metadata": {"name": "airflow-metadata", "namespace": "airflow"},
            "data": {"connection": b64(metadata_connection(env))},
        }
    )
    for (namespace, name), files in CONFIGMAPS.items():
        items.append(
            {
                "apiVersion": "v1",
                "kind": "ConfigMap",
                "metadata": {"name": name, "namespace": namespace},
                "data": {path.name: path.read_text() for path in files},
            }
        )
    return items


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true", help="only list missing variable names")
    args = parser.parse_args(argv)
    env = read_env()
    missing = needed(env)
    if missing:
        print("missing in dataplatform/.env: " + ", ".join(missing), file=sys.stderr)
        return 1
    if args.check:
        print(f"{len(SECRETS) + 1} Secrets and {len(CONFIGMAPS)} ConfigMap can be made")
        return 0
    document = json.dumps({"apiVersion": "v1", "kind": "List", "items": manifests(env)})
    proc = subprocess.run(["kubectl", "apply", "-f", "-"], input=document, capture_output=True, text=True)
    sys.stdout.write(proc.stdout)  # "secret/<name> created": names only
    if proc.returncode != 0:
        print("kubectl apply failed (its message is not shown, it may quote a value)", file=sys.stderr)
    return proc.returncode


if __name__ == "__main__":
    sys.exit(main())
