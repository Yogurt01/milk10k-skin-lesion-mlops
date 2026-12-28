"""Size of the full-set lake: `gcloud storage du -s` per prefix of the lake bucket, in bytes, GB and GiB.

Counted (docs/gke-design.md §3.2): raw/ (the unpacked members of the snapshot) and warehouse/ (the Iceberg tables of
catalog lakegcs). Listed, not counted: unpack-state/ (the unpack's progress markers), backups/ (catalog dumps) and
reports/. The zip is in the landing bucket, which is not part of the lake. The bucket is printed as <lake bucket>;
the project comes from GKE_PROJECT in dataplatform/.env and is never printed.

Exit codes: 0 the counted total is at least 100 GB (10^9 bytes); 1 below; 2 gcloud failed on a counted prefix
(an empty prefix is 0 bytes, not a failure).
Usage (session shell, gcloud configuration of the block): python3 deploy/scripts/lake_size.py
"""

from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

ENV_FILE = Path(__file__).resolve().parents[2] / ".env"
COUNTED = ("raw/", "warehouse/")
LISTED = ("unpack-state/", "backups/", "reports/")
THRESHOLD = 100 * 10**9


def project(env_file: Path = ENV_FILE) -> str:
    for line in env_file.read_text().splitlines():
        if line.startswith("GKE_PROJECT="):
            return line.split("=", 1)[1].strip()
    raise SystemExit("GKE_PROJECT is not set in dataplatform/.env")


def gcloud_du(url: str) -> subprocess.CompletedProcess:
    env = {**os.environ, "CLOUDSDK_CORE_DISABLE_PROMPTS": "1"}
    return subprocess.run(
        ["gcloud", "storage", "du", "-s", url], capture_output=True, text=True, stdin=subprocess.DEVNULL, env=env
    )


def parse_du(stdout: str) -> int:
    """`<bytes>  gs://...` (one summary line per URL)."""
    total = 0
    for line in stdout.splitlines():
        if line.strip():
            total += int(line.split()[0])
    return total


def row(label: str, size: int) -> str:
    return f"{label:<36} {size:>17,} B  {size / 1e9:>9.2f} GB  {size / 2**30:>9.2f} GiB"


def main(du: Callable[[str], subprocess.CompletedProcess] = gcloud_du, bucket: str | None = None) -> int:
    bucket = bucket or f"{project()}-dp-lake"
    sizes: dict[str, int] = {}
    for prefix in (*COUNTED, *LISTED):
        result = du(f"gs://{bucket}/{prefix}")
        if result.returncode != 0:
            if "matched no objects" in result.stderr:  # an empty prefix (gcloud exits 1): 0 bytes
                sizes[prefix] = 0
                continue
            if prefix in COUNTED:
                print(f"gcloud storage du failed on <lake bucket>/{prefix}", file=sys.stderr)
                return 2
            sizes[prefix] = 0
            continue
        sizes[prefix] = parse_du(result.stdout)
    total = sum(sizes[p] for p in COUNTED)
    print("counted:")
    for prefix in COUNTED:
        print("  " + row(f"<lake bucket>/{prefix}", sizes[prefix]))
    print("  " + row("total", total))
    print("listed, not counted:")
    for prefix in LISTED:
        print("  " + row(f"<lake bucket>/{prefix}", sizes[prefix]))
    verdict = "at least" if total >= THRESHOLD else "BELOW"
    print(f"lake size {verdict} 100 GB ({total / 1e9:.2f} GB = {total / 2**30:.2f} GiB)")
    return 0 if total >= THRESHOLD else 1


if __name__ == "__main__":
    sys.exit(main())
