"""Leftover check of the GKE block: list every billable resource type in the project, after each session.

Run: `make -C dataplatform gke-leftover-check` (or `python3 deploy/scripts/leftover_check.py`). It reads the project
from the active gcloud configuration and asks the project itself, not the Terraform state, so a lost state cannot hide
a running resource. Only read calls (`list`, `du`); nothing is changed.

Expected between sessions (kept by the base root): the disk `dp-catalog`, the buckets `<project>-dp-landing` and
`<project>-dp-lake`, the repository `milk10k-data`. Everything else that is found is a leftover.
A resource type whose API is not enabled cannot hold a resource and is reported as "API off".

Exit codes: 0 nothing unexpected, 1 a leftover was found, 2 a gcloud call failed for another reason.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass

# (label, gcloud arguments, field that names an item)
CHECKS: list[tuple[str, list[str], str]] = [
    ("GKE clusters", ["container", "clusters", "list"], "name"),
    ("VM instances", ["compute", "instances", "list"], "name"),
    ("disks", ["compute", "disks", "list"], "name"),
    ("snapshots", ["compute", "snapshots", "list"], "name"),
    ("custom images", ["compute", "images", "list", "--no-standard-images"], "name"),
    ("machine images", ["compute", "machine-images", "list"], "name"),
    ("IP addresses", ["compute", "addresses", "list"], "name"),
    ("forwarding rules (load balancers)", ["compute", "forwarding-rules", "list"], "name"),
    ("target pools", ["compute", "target-pools", "list"], "name"),
    ("backend services", ["compute", "backend-services", "list"], "name"),
    ("Cloud Routers / NAT", ["compute", "routers", "list"], "name"),
    ("VPN tunnels", ["compute", "vpn-tunnels", "list"], "name"),
    ("buckets", ["storage", "buckets", "list"], "name"),
    ("Artifact Registry repositories", ["artifacts", "repositories", "list"], "name"),
    ("Cloud Build builds running", ["builds", "list", "--ongoing", "--region={region}"], "id"),
    (
        "Storage Transfer operations running",
        ["transfer", "operations", "list", "--operation-statuses=in_progress"],
        "name",
    ),
    ("Filestore instances", ["filestore", "instances", "list"], "name"),
    ("Cloud SQL instances", ["sql", "instances", "list"], "name"),
    ("Memorystore instances", ["redis", "instances", "list", "--region={region}"], "name"),
]

EXPECTED_SERVICES = {
    "artifactregistry.googleapis.com",
    "cloudbuild.googleapis.com",
    "cloudresourcemanager.googleapis.com",
    "compute.googleapis.com",
    "container.googleapis.com",
    "containerregistry.googleapis.com",
    "iam.googleapis.com",
    "iamcredentials.googleapis.com",
    "logging.googleapis.com",
    "monitoring.googleapis.com",
    "oslogin.googleapis.com",
    "pubsub.googleapis.com",
    "serviceusage.googleapis.com",
    "storage.googleapis.com",
    "storage-api.googleapis.com",
    "storage-component.googleapis.com",
    "storagetransfer.googleapis.com",
    # enabled by default in a new project or by GKE itself; no resource of theirs is billed when unused
    "analyticshub.googleapis.com",
    "bigquery.googleapis.com",
    "bigqueryconnection.googleapis.com",
    "bigquerydatapolicy.googleapis.com",
    "bigquerymigration.googleapis.com",
    "bigqueryreservation.googleapis.com",
    "bigquerystorage.googleapis.com",
    "cloudapis.googleapis.com",
    "cloudtrace.googleapis.com",
    "dataform.googleapis.com",
    "dataplex.googleapis.com",
    "datastore.googleapis.com",
    "gkebackup.googleapis.com",
    "networkconnectivity.googleapis.com",
    "servicemanagement.googleapis.com",
    "sql-component.googleapis.com",
    "autoscaling.googleapis.com",
    "containerfilesystem.googleapis.com",
    "dns.googleapis.com",
    # dependents seen in the real project's audit log (no resource of theirs is billed when unused; the resource
    # checks above still list Filestore instances): with cloudapis at project creation
    "apptopology.googleapis.com",
    "bigquerydatatransfer.googleapis.com",
    "telemetry.googleapis.com",
    # with compute
    "backupdr.googleapis.com",
    "servicenetworking.googleapis.com",
    # with container
    "file.googleapis.com",
}

API_OFF_MARKERS = ("SERVICE_DISABLED", "has not been used in project", "is disabled", "API has not been enabled")

Runner = Callable[[list[str]], tuple[int, str, str]]


@dataclass
class Finding:
    label: str
    names: list[str]
    unexpected: list[str]
    note: str = ""


CALL_TIMEOUT_S = 120


def run_gcloud(args: list[str]) -> tuple[int, str, str]:
    """Run gcloud with JSON output; returns (exit code, stdout, stderr).

    Prompts are off and stdin is closed: for a disabled API gcloud would otherwise ask "enable and retry? (y/N)" and
    wait for ever. A call that still hangs counts as a failed call (the check is then incomplete, exit 2).
    """
    env = os.environ | {"CLOUDSDK_CORE_DISABLE_PROMPTS": "1"}
    try:
        proc = subprocess.run(["gcloud", *args, "--format=json"], capture_output=True, text=True, check=False,
                              stdin=subprocess.DEVNULL, env=env, timeout=CALL_TIMEOUT_S)  # fmt: skip
    except subprocess.TimeoutExpired:
        return 124, "", f"no answer within {CALL_TIMEOUT_S} s"
    return proc.returncode, proc.stdout, proc.stderr


def expected_names(project: str) -> dict[str, set[str]]:
    return {
        "disks": {"dp-catalog"},
        "buckets": {f"{project}-dp-landing", f"{project}-dp-lake"},
        "Artifact Registry repositories": {"milk10k-data"},
    }


def _short(name: str) -> str:
    """Last path element of a resource name (repositories and operations come as full paths)."""
    return name.rstrip("/").rsplit("/", 1)[-1]


def check(project: str, region: str, runner: Runner = run_gcloud) -> tuple[list[Finding], list[str]]:
    """All findings, and the error lines of calls that failed for a reason other than a disabled API."""
    findings: list[Finding] = []
    errors: list[str] = []
    expected = expected_names(project)
    for label, args, field in CHECKS:
        argv = [a.format(region=region) for a in args] + [f"--project={project}"]
        code, out, err = runner(argv)
        if code != 0:
            if any(marker in err for marker in API_OFF_MARKERS):
                findings.append(Finding(label, [], [], note="API off"))
            else:
                errors.append(f"{label}: gcloud {' '.join(argv)} failed: {err.strip().splitlines()[-1:] or ['?']}")
            continue
        items = json.loads(out or "[]")
        names = sorted(_short(str(item.get(field, "?"))) for item in items)
        unexpected = [n for n in names if n not in expected.get(label, set())]
        findings.append(Finding(label, names, unexpected))
    code, out, err = runner(["services", "list", "--enabled", f"--project={project}"])
    if code == 0:
        enabled = {_short(s.get("config", {}).get("name") or s.get("name", "?")) for s in json.loads(out or "[]")}
        extra = sorted(enabled - EXPECTED_SERVICES)
        findings.append(Finding("enabled APIs not in the plan (look by hand)", extra, extra))
    else:
        errors.append(f"enabled APIs: {err.strip()}")
    return findings, errors


def report(findings: list[Finding], errors: list[str]) -> int:
    for f in findings:
        if f.note:
            status = f.note
        elif f.unexpected:
            status = "LEFTOVER: " + ", ".join(f.unexpected)
        elif f.names:
            status = "expected only: " + ", ".join(f.names)
        else:
            status = "none"
        print(f"{f.label:<45} {status}")
    for line in errors:
        print(f"ERROR {line}")
    leftovers = [f for f in findings if f.unexpected]
    if errors:
        print("leftover check: INCOMPLETE (a call failed)")
        return 2
    print("leftover check: " + ("LEFTOVERS FOUND" if leftovers else "clean (only the kept resources)"))
    return 1 if leftovers else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--project", help="default: the active gcloud configuration's project")
    parser.add_argument("--region", default="us-central1")
    args = parser.parse_args(argv)
    project = args.project
    if not project:
        code, out, _ = run_gcloud(["config", "get-value", "project"])
        project = json.loads(out) if code == 0 and out.strip() else None
    if not project:
        print("no project: set one with gcloud config set project, or pass --project", file=sys.stderr)
        return 2
    return report(*check(project, args.region))


if __name__ == "__main__":
    sys.exit(main())
