"""Sample `docker stats` of one Compose project and report the peak memory per service and of the total.

    python3 tools/sample_stats.py --project milk10k-data --seconds 180 [--every 5]

SIGTERM ends the sampling early and still prints the report (a caller can sample exactly one command).

The total peak is the largest sum within one sample (not the sum of the per-service peaks); both are printed.
Job containers that Airflow starts (label dp.stage, not Compose services) are counted too, as "job-<task>".
Memory as docker reports it (cgroup usage without the page cache), in MiB.
"""

from __future__ import annotations

import argparse
import json
import re
import signal
import subprocess
import sys
import time

UNITS = {"b": 1 / 2**20, "kib": 1 / 1024, "kb": 1 / 1024, "mib": 1, "mb": 1, "gib": 1024, "gb": 1024}


def mib(text: str) -> float:
    match = re.fullmatch(r"([\d.]+)\s*([a-zA-Z]+)", text.strip())
    if not match:
        raise ValueError(f"cannot parse memory size {text!r}")
    return float(match.group(1)) * UNITS[match.group(2).lower()]


def _ps(label: str, fmt: str) -> list[str]:
    return subprocess.run(
        ["docker", "ps", "--no-trunc", "--filter", f"label={label}", "--format", fmt],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split("\n")


def sample(project: str) -> dict[str, tuple[float, float]]:
    """{service: (used MiB, limit MiB)} for the running containers of the project and the DAG's job containers."""
    ids = [line for line in _ps(f"com.docker.compose.project={project}", "{{.ID}}") if line]
    jobs = dict(line.split(" ", 1) for line in _ps("dp.stage", '{{.ID}} job-{{.Label "dp.task"}}') if " " in line)
    ids += list(jobs)
    if not ids:
        return {}
    out = subprocess.run(
        ["docker", "stats", "--no-stream", "--format", "{{json .}}", *ids], capture_output=True, text=True, check=False
    ).stdout  # a job container may exit between ps and stats
    prefix = f"{project}-"
    result = {}
    for line in out.splitlines():
        row = json.loads(line)
        used, limit = (mib(part) for part in row["MemUsage"].split("/"))
        if limit == 0:  # a container that is just stopping reports 0B / 0B
            continue
        job = next((task for cid, task in jobs.items() if cid.startswith(row["ID"])), None)
        name = job or row["Name"].removeprefix(prefix)
        result[re.sub(r"-\d+$", "", name)] = (used, limit)
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--project", required=True)
    parser.add_argument("--seconds", type=int, default=120)
    parser.add_argument("--every", type=int, default=5)
    args = parser.parse_args()
    peaks: dict[str, float] = {}
    limits: dict[str, float] = {}
    total_peak, samples, start = 0.0, 0, time.monotonic()
    stopped = []
    signal.signal(signal.SIGTERM, lambda *_: stopped.append(True))
    while time.monotonic() - start < args.seconds and not stopped:
        current = sample(args.project)
        if current:
            samples += 1
            for service, (used, limit) in current.items():
                peaks[service] = max(peaks.get(service, 0.0), used)
                limits[service] = max(limits.get(service, 0.0), limit)
            total_peak = max(total_peak, sum(used for used, _ in current.values()))
        end = time.monotonic() + args.every
        while not stopped and time.monotonic() < end:
            time.sleep(0.5)
    if not samples:
        print(f"no running containers in project {args.project}", file=sys.stderr)
        return 1
    elapsed = round(time.monotonic() - start)
    print(f"{samples} samples over {elapsed} s (every {args.every} s), project {args.project}")
    print(f"{'service':<22} {'peak MiB':>9} {'limit MiB':>10} {'peak/limit':>10}")
    for service in sorted(peaks, key=peaks.get, reverse=True):
        print(
            f"{service:<22} {peaks[service]:>9.0f} {limits[service]:>10.0f} {peaks[service] / limits[service]:>10.0%}"
        )
    print(f"{'total (peak sample)':<22} {total_peak:>9.0f}")
    print(f"{'sum of service peaks':<22} {sum(peaks.values()):>9.0f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
