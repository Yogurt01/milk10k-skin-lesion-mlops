"""Render the session manifests: kustomize a folder of deploy/k8s, or read single files, and fill in GKE_PROJECT.

The manifests hold the placeholder GKE_PROJECT where a name holds the project id (registry path, bucket names, the
catalog disk, the Workload Identity account). This script replaces it with GKE_PROJECT from dataplatform/.env and
writes the result to stdout for `kubectl apply -f -`. It refuses to write that to a terminal, so the id is not
shown; --placeholder keeps the placeholder (for offline checks and review).

    python3 deploy/scripts/k8s_render.py deploy/k8s/lake | kubectl apply -f -
    python3 deploy/scripts/k8s_render.py deploy/k8s/batch/silver-sample.yaml | kubectl apply -f -
    python3 deploy/scripts/k8s_render.py --placeholder deploy/k8s/lake deploy/k8s/batch/sample-load.yaml
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PLACEHOLDER = "GKE_PROJECT"


def project_id(env_file: Path = ROOT / ".env") -> str:
    for line in env_file.read_text().splitlines():
        if line.startswith(f"{PLACEHOLDER}="):
            value = line.split("=", 1)[1].strip()
            if value:
                return value
    raise SystemExit(f"{PLACEHOLDER} is not set in dataplatform/.env")


def render(path: Path) -> str:
    if path.is_dir():
        proc = subprocess.run(["kubectl", "kustomize", str(path)], capture_output=True, text=True)
        if proc.returncode != 0:
            raise SystemExit(f"kustomize failed for {path.name}: {proc.stderr.strip()}")
        return proc.stdout
    return path.read_text()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("paths", nargs="+", type=Path)
    parser.add_argument("--placeholder", action="store_true", help=f"keep {PLACEHOLDER} (offline checks)")
    args = parser.parse_args(argv)
    documents = "\n---\n".join(render(path).strip() for path in args.paths) + "\n"
    if not args.placeholder:
        if sys.stdout.isatty():
            print("refusing to print the filled-in manifests: pipe them to kubectl apply -f -", file=sys.stderr)
            return 2
        documents = documents.replace(PLACEHOLDER, project_id())
    sys.stdout.write(documents)
    return 0


if __name__ == "__main__":
    sys.exit(main())
