"""Print the full-set SparkApplications with their row counts and durations (runbook steps 13 and 14).

Run from the repository root. Reads the kubeconfig from DP_DATA_DIR/gke/kubeconfig (dataplatform/.env); prints
states, table names, row counts and minutes only, no paths or ids.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import datetime

from show_unpack_check import kubeconfig

APPS = ("full-bronze", "full-silver")


def when(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def main() -> int:
    env = dict(os.environ, KUBECONFIG=kubeconfig())
    kubectl = ["kubectl", "-n", "batch"]
    print(subprocess.run([*kubectl, "get", "sparkapplication"], env=env, capture_output=True, text=True).stdout)
    done = 0
    for app in APPS:
        status = json.loads(
            subprocess.run(
                [*kubectl, "get", "sparkapplication", app, "-o", "json"], env=env, capture_output=True, text=True
            ).stdout
            or "{}"
        ).get("status", {})
        state = status.get("applicationState", {}).get("state", "not found")
        minutes = ""
        if status.get("terminationTime"):
            took = when(status["terminationTime"]) - when(status["lastSubmissionAttemptTime"])
            minutes = f", {took.total_seconds() / 60:.1f} min from submission to end"
        print(f"{app}: {state}{minutes}")
        logs = subprocess.run([*kubectl, "logs", f"{app}-driver"], env=env, capture_output=True, text=True).stdout
        start = logs.find('{\n  "job"')
        if start >= 0:
            report = json.loads(logs[start : logs.index("\n}\n", start) + 2])
            for table in report["tables"]:
                print(f"  {table['table']:<44} {table['table_rows']:>9,} rows")
        done += state == "COMPLETED"
    return 0 if done == len(APPS) else 1


if __name__ == "__main__":
    sys.exit(main())
