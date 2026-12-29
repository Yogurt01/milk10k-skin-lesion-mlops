"""Check that the newest GX fault-demo run of lake_batch stopped at the gate (reads the Airflow CLI's JSON on stdin).

    airflow dags list-runs lake_batch -o json | python3 fault_run_check.py latest-run
    airflow tasks states-for-dag-run lake_batch <run> -o json | python3 fault_run_check.py states

latest-run prints the id of the newest run whose id starts with fault_demo__ (make airflow-fault-demo sets it) and
fails unless that run has ended failed. states prints one line per task and fails unless: every task before the gate
succeeded, gx_gate failed, every data task after it is upstream_failed or skipped (none ran), and drop_faults, the
clean-up of the faulty copy that runs even after a failed gate, succeeded.
"""

from __future__ import annotations

import json
import sys

RUN_PREFIX = "fault_demo__"
GATE = "gx_gate"
BEFORE_GATE = ("upload_images", "bronze", "silver", "image_stats", "choose_gate_input", "prepare_faults")
AFTER_GATE = ("gold", "feast_materialize", "snapshot_report")
CLEANUP = ("drop_faults",)
NOT_RUN = ("upstream_failed", "skipped")

EXPECTED: dict[str, tuple[str, ...]] = {
    **{task: ("success",) for task in BEFORE_GATE},
    GATE: ("failed",),
    **{task: NOT_RUN for task in AFTER_GATE},
    **{task: ("success",) for task in CLEANUP},
}


def latest_fault_run(runs: list[dict]) -> tuple[str, str] | None:
    """(run_id, state) of the newest fault-demo run, or None."""
    fault = [r for r in runs if str(r.get("run_id", "")).startswith(RUN_PREFIX)]
    if not fault:
        return None
    newest = max(fault, key=lambda r: str(r.get("run_after") or r.get("start_date") or r["run_id"]))
    return newest["run_id"], str(newest.get("state"))


def problems(states: dict[str, str]) -> list[str]:
    """What differs from a run that stopped at the gate; empty when it did."""
    out = [f"{t}: {states.get(t, 'missing')}, expected {' or '.join(ok)}" for t, ok in EXPECTED.items()
           if states.get(t) not in ok]  # fmt: skip
    out += [f"{t}: not part of the expected graph" for t in sorted(set(states) - set(EXPECTED))]
    return out


def main(argv: list[str]) -> int:
    if len(argv) != 2 or argv[1] not in ("latest-run", "states"):
        print(__doc__.strip().splitlines()[0], file=sys.stderr)
        return 2
    rows = json.load(sys.stdin)
    if argv[1] == "latest-run":
        found = latest_fault_run(rows)
        if found is None:
            print(f"no lake_batch run with an id starting {RUN_PREFIX} (make airflow-fault-demo)", file=sys.stderr)
            return 1
        run_id, state = found
        if state != "failed":
            print(f"{run_id}: run state {state}, expected failed", file=sys.stderr)
            return 1
        print(run_id)
        return 0
    states = {r["task_id"]: str(r.get("state")) for r in rows}
    for task in [*EXPECTED, *sorted(set(states) - set(EXPECTED))]:
        print(f"{task:<20} {states.get(task, 'missing')}")
    found = problems(states)
    for line in found:
        print(f"not stopped at the gate: {line}", file=sys.stderr)
    if not found:
        print("fault run stopped at gx_gate: nothing after the gate ran; drop_faults cleaned up")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
