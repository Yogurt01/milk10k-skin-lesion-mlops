"""Print the stream on GKE for the session screenshots (runbook step 15a). Run from the repository root.

    python3 dataplatform/deploy/scripts/show_stream.py flink     # FlinkDeployments, their pods, checkpoints
    python3 dataplatform/deploy/scripts/show_stream.py windows   # window records of stream-check
    python3 dataplatform/deploy/scripts/show_stream.py lag       # topics and consumer-group lag
    python3 dataplatform/deploy/scripts/show_stream.py cdc       # change events of cdc-check, then the windows
    python3 dataplatform/deploy/scripts/show_stream.py feast     # feast-apply views, freshen pushes, its lag

Reads the kubeconfig from DP_DATA_DIR/gke/kubeconfig (dataplatform/.env). Everything printed goes through the
redaction filter (redact.py); no -o wide, no addresses, no consumer hosts.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from datetime import UTC, datetime

from redact import load_pairs, mask
from show_unpack_check import kubeconfig

JOBS = ("flink-lesion-activity", "flink-patient-visits")
GROUPS = ("flink-lesion-activity", "flink-patient-visits")
FRESHEN = "feast-freshen"
KAFKA = ["exec", "-n", "stream", "kafka-0", "--", "/opt/kafka/bin/"]


def kubectl(*args: str) -> str:
    env = {"KUBECONFIG": kubeconfig(), "PATH": "/usr/local/bin:/usr/bin:/bin"}
    return subprocess.run(["kubectl", *args], env=env, capture_output=True, text=True).stdout


def kafka(tool: str, *args: str) -> str:
    return kubectl(*KAFKA[:-1], KAFKA[-1] + tool, "--bootstrap-server", "kafka:19092", *args)


def flink() -> str:
    out = [
        kubectl("get", "flinkdeployment", "-n", "stream"),
        kubectl("get", "pods", "-n", "stream", "-l", "type=flink-native-kubernetes"),
    ]
    for job in JOBS:
        done = re.findall(r"Completed checkpoint (\d+) for job \w+ \((\d+) bytes, checkpointDuration=(\d+) ms",
                          kubectl("logs", "-n", "stream", f"deploy/{job}"))  # fmt: skip
        if done:
            number, size, ms = done[-1]
            out.append(f"{job}: {len(done)} checkpoints completed in this log, last #{number} ({size} bytes, {ms} ms)")
        else:
            out.append(f"{job}: no completed checkpoint in the log yet")
    return "\n".join(out) + "\n"


def windows() -> str:
    """The records stream-check printed, one line each: key, window bounds and the first counts."""
    out, topic = [], ""
    for line in kubectl("logs", "job/stream-check", "-n", "stream").splitlines():
        if line.startswith("stream.") and "records" in line:
            topic = line.split(":")[0]
            out += ["", line, f"{'KEY':<12} {'WINDOW_START':<26} {'WINDOW_END':<26} COUNTS"]
        elif line.startswith("    {") and topic:
            rec = json.loads(line)
            key = rec.get("lesion_id") or rec.get("patient_id")
            counts = ", ".join(f"{k}={v}" for k, v in rec.items() if k.startswith("n_"))
            out.append(f"{key:<12} {rec['window_start']:<26} {rec['window_end']:<26} {counts}")
    return "\n".join(out[1:]) + "\n"


def cdc() -> str:
    """The change events cdc-check printed (one line each), then the window records of stream-check."""
    out, topic = [], ""
    for line in kubectl("logs", "job/cdc-check", "-n", "stream").splitlines():
        if line.startswith("cdc.") and "records" in line:
            topic = line.split(":")[0]
            out += ["", line]
            if "visits" in topic:
                out.append(f"{'OP':<3} {'VISIT':>7} {'PATIENT':<10} {'VISIT_AT':<26} {'TYPE':<14} SOURCE_TS")
            else:
                out.append(f"{'OP':<3} {'OBS':>7} {'LESION':<11} {'OBSERVED_AT':<26} {'DIAM_MM':>7} SOURCE_TS")
        elif line.startswith("    {") and topic:
            r = json.loads(line)
            ts = r.get("__source_ts_ms")
            src = "" if ts is None else datetime.fromtimestamp(ts / 1000, UTC).strftime("%H:%M:%S.%f")[:-3] + "Z"
            if "visits" in topic:
                row = f"{r['__op']:<3} {r['visit_id']:>7} {r['patient_id']:<10} {r['visit_at']:<26} "
                row += f"{r['visit_type']:<14} "
            else:
                diam = r.get("diameter_mm")
                d = "" if diam is None else f"{diam:.1f}"
                row = f"{r['__op']:<3} {r['observation_id']:>7} {r['lesion_id']:<11} {r['observed_at']:<26} {d:>7} "
            out.append(row + src)
    return "\n".join(out[1:]) + "\n\n" + windows()


def group_rows(groups: tuple[str, ...]) -> list[str]:
    rows = [f"{'GROUP':<24} {'TOPIC':<32} {'PARTITION':>9} {'COMMITTED':>10} {'LOG-END':>8} {'LAG':>5}"]
    for group in groups:
        for line in kafka("kafka-consumer-groups.sh", "--describe", "--group", group).splitlines():
            cols = line.split()
            if cols and cols[0] == group:
                rows.append(f"{cols[0]:<24} {cols[1]:<32} {cols[2]:>9} {cols[3]:>10} {cols[4]:>8} {cols[5]:>5}")
    return rows


def feast() -> str:
    """feast-apply's view lines, the freshen consumer's start and last pushes, and its group lag."""
    keep = ("Created", "Deploying", "Applying", "push table", "No changes")
    apply_lines = [
        line for line in kubectl("logs", "job/feast-apply", "-n", "batch").splitlines() if any(k in line for k in keep)
    ]
    log = kubectl("logs", "-n", "batch", "deploy/feast-freshen").splitlines()
    start = [line for line in log if "subscribed" in line][:1]
    pushes = [line for line in log if " pushed " in line]
    out = [
        "feast-apply",
        *apply_lines,
        "",
        "freshen consumer",
        *start,
        f"{len(pushes)} pushes, last 5:",
        *pushes[-5:],
        "",
    ]
    return "\n".join(out + group_rows((FRESHEN,))) + "\n"


def lag() -> str:
    topics = [f"{'TOPIC':<32} {'PARTITIONS':>10}  RETENTION"]
    for line in sorted(kafka("kafka-topics.sh", "--describe", "--exclude-internal").splitlines()):
        found = re.match(r"Topic:\s+(\S+).*PartitionCount:\s+(\d+).*retention\.ms=(-?\d+)", line)
        if found:
            name, parts, ms = found.groups()
            keep = "unlimited" if ms == "-1" else f"{int(ms) // 86_400_000} days"
            topics.append(f"{name:<32} {parts:>10}  {keep}")
    rows = group_rows(GROUPS + ((FRESHEN,) if "--freshen" in sys.argv else ()))
    return "topics\n" + "\n".join(topics) + "\n\nconsumer groups\n" + "\n".join(rows) + "\n"


def main(argv: list[str]) -> int:
    shows = {"flink": flink, "windows": windows, "lag": lag, "cdc": cdc, "feast": feast}
    if not argv or argv[0] not in shows:
        print(__doc__.strip().splitlines()[0], file=sys.stderr)
        return 2
    sys.stdout.write(mask(shows[argv[0]](), load_pairs()))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
