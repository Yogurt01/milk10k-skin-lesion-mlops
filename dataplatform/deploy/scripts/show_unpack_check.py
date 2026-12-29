"""Print the in-pod unpack check summary of the full-unpack Job (runbook step 12). Run from the repository root.

Reads the kubeconfig from DP_DATA_DIR/gke/kubeconfig (dataplatform/.env); prints counts only, no paths or ids.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path


def kubeconfig() -> str:
    for line in Path("dataplatform/.env").read_text().splitlines():
        if line.startswith("DP_DATA_DIR="):
            return str(Path(line.split("=", 1)[1].strip()) / "gke" / "kubeconfig")
    sys.exit("DP_DATA_DIR is not set in dataplatform/.env")


def main() -> int:
    env = dict(os.environ, KUBECONFIG=kubeconfig())
    kubectl = ["kubectl", "-n", "batch"]
    print(subprocess.run([*kubectl, "get", "job", "full-unpack"], env=env, capture_output=True, text=True).stdout)
    logs = subprocess.run(
        [*kubectl, "logs", "job/full-unpack", "-c", "unpack"], env=env, capture_output=True, text=True, check=True
    ).stdout
    s = json.loads(logs[logs.rfind("\n{\n") + 1 :])
    cd, mk, io = s["central_directory"], s["markers"], s["image_objects"]
    print("unpack check:", s["check"])
    print(f"central directory   {cd['members']:>9,} members  {cd['member_bytes']:>17,} bytes")
    print(
        f"members checked     {mk['members_checked']:>9,} members  {mk['bytes_checked']:>17,} bytes"
        f"  (CRC-32, {mk['batches_marked']} batches)"
    )
    print(
        f"mismatches with the index: {len(mk['mismatched_with_index'])}; "
        f"batches missing {len(mk['batches_missing'])}, failed {len(mk['batches_failed'])}"
    )
    print(
        f"image objects       {io['count']:>9,} objects  {io['bytes']:>17,} bytes"
        f"  (not in the index {len(io['not_in_the_index'])}, missing {len(io['missing'])})"
    )
    for kind, v in cd["by_content_type"].items():
        print(f"  {kind:<12} {v['members']:>9,} members  {v['bytes']:>17,} bytes")
    return 0 if s["check"] == "passed" else 1


if __name__ == "__main__":
    sys.exit(main())
