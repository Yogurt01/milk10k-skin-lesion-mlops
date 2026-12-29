"""Print the stream on GKE for the session screenshots (runbook step 15a). Run from the repository root.

    python3 dataplatform/deploy/scripts/show_stream.py flink     # FlinkDeployments, their pods, checkpoints
    python3 dataplatform/deploy/scripts/show_stream.py windows   # window records of stream-check
    python3 dataplatform/deploy/scripts/show_stream.py lag       # topics and consumer-group lag

Reads the kubeconfig from DP_DATA_DIR/gke/kubeconfig (dataplatform/.env). Everything printed goes through the
redaction filter (redact.py); no -o wide, no addresses, no consumer hosts.
"""

from __future__ import annotations

import re
import subprocess
import sys

from redact import load_pairs, mask
from show_unpack_check import kubeconfig

JOBS = ("flink-lesion-activity", "flink-patient-visits")
GROUPS = ("flink-lesion-activity", "flink-patient-visits")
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
    lines = kubectl("logs", "job/stream-check", "-n", "stream").splitlines()
    return "\n".join(line for line in lines if line.startswith(("==", "stream.", "p", "    {"))) + "\n"


def lag() -> str:
    topics = [
        re.sub(r"\s+", "  ", re.sub(r"TopicId: \S+\s+", "", line)).strip()
        for line in kafka("kafka-topics.sh", "--describe", "--exclude-internal").splitlines()
        if line.startswith("Topic:")
    ]
    rows = [f"{'GROUP':<24} {'TOPIC':<32} {'PARTITION':>9} {'COMMITTED':>10} {'LOG-END':>8} {'LAG':>5}"]
    for group in GROUPS:
        for line in kafka("kafka-consumer-groups.sh", "--describe", "--group", group).splitlines():
            cols = line.split()
            if cols and cols[0] == group:
                rows.append(f"{cols[0]:<24} {cols[1]:<32} {cols[2]:>9} {cols[3]:>10} {cols[4]:>8} {cols[5]:>5}")
    return "topics\n" + "\n".join(topics) + "\n\nconsumer groups\n" + "\n".join(rows) + "\n"


def main(argv: list[str]) -> int:
    shows = {"flink": flink, "windows": windows, "lag": lag}
    if len(argv) != 1 or argv[0] not in shows:
        print(__doc__.strip().splitlines()[0], file=sys.stderr)
        return 2
    sys.stdout.write(mask(shows[argv[0]](), load_pairs()))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
