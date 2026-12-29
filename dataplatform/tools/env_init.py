"""Create dataplatform/.env from .env.example when it is missing and fill every empty credential; print names only.

    python3 tools/env_init.py .env            # make env

Existing non-empty values are never changed. User names get fixed names; passwords and keys get random hex values
(URL-safe, because several go into connection strings); the Airflow and Feast values come from airflow_secrets.py.
DP_DATA_DIR and DP_REPORTS_DIR are folders outside the repository: they are taken from the environment when set there
and are otherwise reported as still to set. Host ports, the Jenkins account and the drift demo's values stay empty
(all optional). The file keeps mode 600.
"""

from __future__ import annotations

import os
import secrets
import sys
from pathlib import Path

from airflow_secrets import FEAST_GENERATORS, GENERATORS, fill


def _hex() -> str:
    return secrets.token_hex(24)


LAKE_GENERATORS = {
    "MINIO_ROOT_USER": lambda: "minioroot",
    "MINIO_ROOT_PASSWORD": _hex,
    "LAKE_S3_ACCESS_KEY": lambda: "lake",  # the MinIO user that minio/init.sh creates is named after its access key
    "LAKE_S3_SECRET_KEY": _hex,
    "CATALOG_DB_USER": lambda: "catalog",
    "CATALOG_DB_PASSWORD": _hex,
}
CLINIC_GENERATORS = {
    "CLINIC_DB_USER": lambda: "clinic",
    "CLINIC_DB_PASSWORD": _hex,
    "CLINIC_READER_USER": lambda: "clinic_reader",
    "CLINIC_READER_PASSWORD": _hex,
    "CLINIC_CDC_USER": lambda: "clinic_cdc",
    "CLINIC_CDC_PASSWORD": _hex,
}
ALL_GENERATORS = {**LAKE_GENERATORS, **CLINIC_GENERATORS, **GENERATORS, **FEAST_GENERATORS}
FOLDERS = ("DP_DATA_DIR", "DP_REPORTS_DIR")


def value_of(text: str, name: str) -> str:
    for line in text.splitlines():
        if line.startswith(f"{name}="):
            return line.split("=", 1)[1].strip()
    return ""


def init(text: str, environ: dict[str, str]) -> tuple[str, list[str], list[str]]:
    """Return the new text, the names that were set and the folder names that are still empty."""
    folders = {name: (lambda v=environ[name]: v) for name in FOLDERS if environ.get(name) and not value_of(text, name)}
    text, added = fill(text, {**folders, **ALL_GENERATORS})
    missing = [name for name in FOLDERS if not value_of(text, name)]
    return text, added, missing


def main() -> int:
    path = Path(sys.argv[1] if len(sys.argv) > 1 else ".env").resolve()  # write through a symlinked .env
    example = path.with_name(".env.example")
    created = not path.is_file()
    if created:
        if not example.is_file():
            print(f"{example.name} not found next to {path.name}", file=sys.stderr)
            return 1
        source = example.read_text()
    else:
        source = path.read_text()
    text, added, missing = init(source, dict(os.environ))
    if created or added:
        tmp = path.with_name(path.name + ".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(text)
        os.replace(tmp, path)
    os.chmod(path, 0o600)
    if created:
        print(f"created {path.name} from {example.name}")
    print("set: " + (", ".join(added) if added else "nothing (every credential already set)"))
    if missing:
        print(f"still to set in {path.name} (folders outside the repository): " + ", ".join(missing))
    return 0


if __name__ == "__main__":
    sys.exit(main())
