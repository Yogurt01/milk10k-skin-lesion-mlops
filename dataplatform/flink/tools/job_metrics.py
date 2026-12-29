"""Running jobs of the session cluster with records in/out per vertex and late records dropped (Flink REST API).

    python job_metrics.py [--url http://flink-jobmanager:8081]

Counters are summed over the vertex's subtasks; numLateRecordsDropped is the window operator's count of events that
arrived after their window had fired (Table API job: dropped; the DataStream job sends them to its side output).

The JobManager fetches metrics from the TaskManagers only when a metrics request comes in, asynchronously and at most
once per metrics.fetcher.update-interval (10 s by default): the first request after a quiet spell gets an empty list.
So the tool asks again until every vertex has metrics (up to --wait seconds) and prints "no metrics yet" for a
vertex that still has none, never a 0 it did not read.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.request


def get(url: str, path: str):
    with urllib.request.urlopen(url + path, timeout=10) as response:
        return json.load(response)


def metric_names(url: str, job: str, vertex: str) -> list[str]:
    return [m["id"] for m in get(url, f"/jobs/{job}/vertices/{vertex}/metrics")]


def wait_for_metrics(url: str, vertices: list[tuple[str, str]], wait: float, step: float = 2.0) -> set[tuple[str, str]]:
    """(job, vertex) pairs that still have no metrics after asking again for up to `wait` seconds."""
    deadline = time.monotonic() + wait
    missing = {pair for pair in vertices if not metric_names(url, *pair)}
    while missing and time.monotonic() < deadline:
        time.sleep(step)
        missing = {pair for pair in missing if not metric_names(url, *pair)}
    return missing


def summed(url: str, job: str, vertex: str, suffixes: tuple[str, ...]) -> dict[str, float]:
    names = metric_names(url, job, vertex)
    wanted = [n for n in names if n.split(".", 1)[-1] in suffixes or n.endswith(".numLateRecordsDropped")]
    totals: dict[str, float] = {}
    if wanted:
        for metric in get(url, f"/jobs/{job}/vertices/{vertex}/metrics?get={','.join(wanted)}"):
            key = metric["id"].rsplit(".", 1)[-1]
            totals[key] = totals.get(key, 0) + float(metric["value"])
    return totals


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--url", default=os.environ.get("FLINK_URL", "http://flink-jobmanager:8081"))
    parser.add_argument("--wait", type=float, default=30, help="seconds to wait for the metric store (default 30)")
    args = parser.parse_args()
    jobs = [j for j in get(args.url, "/jobs/overview")["jobs"] if j["state"] == "RUNNING"]
    if not jobs:
        print("no running jobs")
        return 0
    details = {job["jid"]: get(args.url, f"/jobs/{job['jid']}") for job in jobs}
    pairs = [(jid, v["id"]) for jid, d in details.items() for v in d["vertices"]]
    missing = wait_for_metrics(args.url, pairs, args.wait)
    for job in jobs:
        detail = get(args.url, f"/jobs/{job['jid']}")
        print(f"{job['name']}  {job['jid']}  RUNNING {detail['duration'] // 1000} s")
        for vertex in detail["vertices"]:
            if (job["jid"], vertex["id"]) in missing:
                name = f"{vertex['name'][:64]:<64} p{vertex['parallelism']}"
                print(f"  {name}  no metrics yet (waited {args.wait:.0f} s)")
                continue
            m = summed(args.url, job["jid"], vertex["id"], ("numRecordsIn", "numRecordsOut"))
            late = f"  late dropped {m['numLateRecordsDropped']:.0f}" if "numLateRecordsDropped" in m else ""
            print(
                f"  {vertex['name'][:64]:<64} p{vertex['parallelism']}  in {m.get('numRecordsIn', 0):>6.0f}"
                f"  out {m.get('numRecordsOut', 0):>6.0f}{late}"
            )
    return 0


if __name__ == "__main__":
    sys.exit(main())
