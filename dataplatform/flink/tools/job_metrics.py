"""Running jobs of the session cluster with records in/out per vertex and late records dropped (Flink REST API).

    python job_metrics.py [--url http://flink-jobmanager:8081]

Counters are summed over the vertex's subtasks; numLateRecordsDropped is the window operator's count of events that
arrived after their window had fired (Table API job: dropped; the DataStream job sends them to its side output).
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.request


def get(url: str, path: str):
    with urllib.request.urlopen(url + path, timeout=10) as response:
        return json.load(response)


def summed(url: str, job: str, vertex: str, suffixes: tuple[str, ...]) -> dict[str, float]:
    names = [m["id"] for m in get(url, f"/jobs/{job}/vertices/{vertex}/metrics")]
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
    args = parser.parse_args()
    jobs = [j for j in get(args.url, "/jobs/overview")["jobs"] if j["state"] == "RUNNING"]
    if not jobs:
        print("no running jobs")
        return 0
    for job in jobs:
        detail = get(args.url, f"/jobs/{job['jid']}")
        print(f"{job['name']}  {job['jid']}  RUNNING {detail['duration'] // 1000} s")
        for vertex in detail["vertices"]:
            m = summed(args.url, job["jid"], vertex["id"], ("numRecordsIn", "numRecordsOut"))
            late = f"  late dropped {m['numLateRecordsDropped']:.0f}" if "numLateRecordsDropped" in m else ""
            print(
                f"  {vertex['name'][:64]:<64} p{vertex['parallelism']}  in {m.get('numRecordsIn', 0):>6.0f}"
                f"  out {m.get('numRecordsOut', 0):>6.0f}{late}"
            )
    return 0


if __name__ == "__main__":
    sys.exit(main())
