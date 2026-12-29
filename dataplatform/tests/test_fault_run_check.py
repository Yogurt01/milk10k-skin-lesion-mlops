"""tools/fault_run_check.py: the expected states follow the lake_batch graph, and any other outcome fails."""

from __future__ import annotations

import io
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import fault_run_check as frc  # noqa: E402

DAG = (ROOT / "airflow/dags/lake_batch.py").read_text()


def dag_graph() -> tuple[dict[str, str], dict[str, set[str]]]:
    """Variable -> task id, and task id -> downstream task ids, read from the DAG file's `>>` lines."""
    names = {v: t for v, t in re.findall(r'^\s+(\w+) = lake_job\(\s*"(\w+)"', DAG, re.M)}
    names |= {v: t for v, t in re.findall(r'^\s+(\w+) = \w+Operator\(task_id="(\w+)"', DAG, re.M)}
    edges: dict[str, set[str]] = {t: set() for t in names.values()}
    for line in re.findall(r"^\s+(\[?\w+.*>>.*)$", DAG, re.M):
        parts = [re.findall(r"\w+", p) for p in line.split(">>")]
        for left, right in zip(parts, parts[1:], strict=False):
            for a in left:
                edges[names[a]] |= {names[b] for b in right}
    return names, edges


def downstream(edges: dict[str, set[str]], task: str) -> set[str]:
    seen, todo = set(), [task]
    while todo:
        for nxt in edges[todo.pop()] - seen:
            seen.add(nxt)
            todo.append(nxt)
    return seen


def test_expected_states_cover_the_dag_and_follow_its_graph():
    names, edges = dag_graph()
    assert set(frc.EXPECTED) == set(names.values())
    after = downstream(edges, frc.GATE)
    assert after == set(frc.AFTER_GATE) | set(frc.CLEANUP)
    assert set(frc.BEFORE_GATE) == set(names.values()) - after - {frc.GATE}
    # the clean-up is the only task after the gate that may run after a failed gate
    assert re.search(r'"drop_faults",.*?trigger_rule=TriggerRule.NONE_SKIPPED', DAG, re.S)


def good_states() -> dict[str, str]:
    states = {t: "success" for t in (*frc.BEFORE_GATE, *frc.CLEANUP)}
    return {**states, frc.GATE: "failed", "gold": "upstream_failed", "feast_materialize": "upstream_failed",
            "snapshot_report": "upstream_failed"}  # fmt: skip


def test_a_run_stopped_at_the_gate_passes():
    assert frc.problems(good_states()) == []
    assert frc.problems({**good_states(), "snapshot_report": "skipped"}) == []


def test_any_other_outcome_fails():
    assert frc.problems({**good_states(), frc.GATE: "success", "gold": "success"})  # gate passed the faulty copy
    assert frc.problems({**good_states(), "gold": "success"})  # a task after the gate ran
    assert frc.problems({**good_states(), "silver": "failed", frc.GATE: "upstream_failed"})  # stopped earlier
    assert frc.problems({**good_states(), "drop_faults": "failed"})  # faulty copy left behind
    missing = dict(good_states())
    del missing["gold"]
    assert frc.problems(missing) == ["gold: missing, expected upstream_failed or skipped"]


def run_main(monkeypatch, capsys, mode: str, rows: list[dict]) -> tuple[int, str, str]:
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(rows)))
    code = frc.main(["fault_run_check.py", mode])
    out = capsys.readouterr()
    return code, out.out, out.err


def test_latest_run_picks_the_newest_fault_run_and_requires_it_failed(monkeypatch, capsys):
    runs = [
        {"run_id": "fault_demo__20261230T010000Z", "state": "failed", "run_after": "2026-12-30T01:00:00+00:00"},
        {"run_id": "fault_demo__20261230T020000Z", "state": "failed", "run_after": "2026-12-30T02:00:00+00:00"},
        {"run_id": "manual__2026-12-30T03:00:00", "state": "success", "run_after": "2026-12-30T03:00:00+00:00"},
    ]
    assert run_main(monkeypatch, capsys, "latest-run", runs)[:2] == (0, "fault_demo__20261230T020000Z\n")
    runs[1]["state"] = "success"
    code, _, err = run_main(monkeypatch, capsys, "latest-run", runs)
    assert code == 1 and "expected failed" in err
    assert run_main(monkeypatch, capsys, "latest-run", runs[2:])[0] == 1


def test_states_prints_every_task_and_fails_on_a_wrong_state(monkeypatch, capsys):
    rows = [{"task_id": t, "state": s} for t, s in good_states().items()]
    code, out, _ = run_main(monkeypatch, capsys, "states", rows)
    assert code == 0 and "stopped at gx_gate" in out and len(out.splitlines()) == len(frc.EXPECTED) + 1
    rows[-1]["state"] = "success"  # snapshot_report ran
    code, _, err = run_main(monkeypatch, capsys, "states", rows)
    assert code == 1 and "snapshot_report: success" in err
