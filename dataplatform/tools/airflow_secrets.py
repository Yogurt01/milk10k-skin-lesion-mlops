"""Fill the missing Airflow (or feature store) secrets in dataplatform/.env with random values; print names only.

    python3 tools/airflow_secrets.py .env            # Airflow (make airflow-secrets)
    python3 tools/airflow_secrets.py .env feast      # Feast registry account and Valkey password (make feast-secrets)

Existing non-empty values are kept (rotating the Fernet key would make stored connections unreadable). Every secret
the Airflow containers need is set explicitly, so no component ever falls back to a generated default (each process
would generate a different one). The file keeps mode 600.
"""

from __future__ import annotations

import base64
import os
import secrets
import sys
from pathlib import Path

GENERATORS = {
    "AIRFLOW_DB_USER": lambda: "airflow",
    "AIRFLOW_DB_PASSWORD": lambda: secrets.token_hex(24),
    "AIRFLOW_ADMIN_PASSWORD": lambda: secrets.token_hex(12),
    # Fernet key: 32 random bytes, URL-safe base64 (cryptography.fernet.Fernet.generate_key() does the same).
    "AIRFLOW_FERNET_KEY": lambda: base64.urlsafe_b64encode(os.urandom(32)).decode(),
    "AIRFLOW_API_SECRET_KEY": lambda: secrets.token_hex(32),
    "AIRFLOW_JWT_SECRET": lambda: secrets.token_hex(32),
}
# Feature store: the registry's own PostgreSQL role on catalog-db and the Valkey password (hex: URL-safe, because both
# are placed in connection strings).
FEAST_GENERATORS = {
    "FEAST_REGISTRY_DB_USER": lambda: "feast",
    "FEAST_REGISTRY_DB_PASSWORD": lambda: secrets.token_hex(24),
    "VALKEY_PASSWORD": lambda: secrets.token_hex(24),
}
GROUPS = {"airflow": GENERATORS, "feast": FEAST_GENERATORS}


def fill(text: str, generators: dict = GENERATORS) -> tuple[str, list[str]]:
    lines = text.splitlines()
    present = {line.split("=", 1)[0]: i for i, line in enumerate(lines) if "=" in line and not line.startswith("#")}
    added = []
    for name, make in generators.items():
        if name in present:
            if lines[present[name]].split("=", 1)[1].strip():
                continue
            lines[present[name]] = f"{name}={make()}"
        else:
            lines.append(f"{name}={make()}")
        added.append(name)
    return "\n".join(lines) + "\n", added


def main() -> int:
    path = Path(sys.argv[1] if len(sys.argv) > 1 else ".env").resolve()  # write through a symlinked .env
    group = sys.argv[2] if len(sys.argv) > 2 else "airflow"
    if not path.is_file():
        print(f"{path} not found: copy .env.example to .env first", file=sys.stderr)
        return 1
    text, added = fill(path.read_text(), GROUPS[group])
    if added:
        tmp = path.with_name(path.name + ".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(text)
        os.replace(tmp, path)
    os.chmod(path, 0o600)
    print("set: " + (", ".join(added) if added else f"nothing (all {group} secrets already set)"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
