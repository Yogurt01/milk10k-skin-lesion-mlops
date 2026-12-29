"""flink/tools/job_metrics.py waits for the JobManager's metric store instead of printing missing counters as 0."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "flink" / "tools"))
import job_metrics  # noqa: E402

JOB, VERTEX = "j1", "v1"
METRICS = [{"id": "0.numRecordsIn"}, {"id": "0.numRecordsOut"}, {"id": "0.numLateRecordsDropped"}]


class FakeFlink:
    """REST answers of a session cluster with one running job; vertex metrics appear after `empty_calls` requests."""

    def __init__(self, empty_calls: int):
        self.empty_calls = empty_calls

    def __call__(self, url: str, path: str):
        if path == "/jobs/overview":
            return {"jobs": [{"jid": JOB, "name": "stream-test", "state": "RUNNING"}]}
        if path == f"/jobs/{JOB}":
            return {"duration": 90_000, "vertices": [{"id": VERTEX, "name": "Source: Kafka", "parallelism": 1}]}
        if path == f"/jobs/{JOB}/vertices/{VERTEX}/metrics":
            if self.empty_calls > 0:
                self.empty_calls -= 1
                return []
            return METRICS
        if path.startswith(f"/jobs/{JOB}/vertices/{VERTEX}/metrics?get="):
            return [{"id": "0.numRecordsIn", "value": "163"}, {"id": "0.numRecordsOut", "value": "161"},
                    {"id": "0.numLateRecordsDropped", "value": "2"}]  # fmt: skip
        raise AssertionError(path)


def run(monkeypatch, capsys, flink: FakeFlink, wait: str) -> str:
    monkeypatch.setattr(job_metrics, "get", flink)
    monkeypatch.setattr(job_metrics.time, "sleep", lambda s: None)
    monkeypatch.setattr(sys, "argv", ["job_metrics.py", "--url", "http://flink", "--wait", wait])
    assert job_metrics.main() == 0
    return capsys.readouterr().out


def test_counts_are_read_after_the_store_fills(monkeypatch, capsys):
    out = run(monkeypatch, capsys, FakeFlink(empty_calls=2), wait="30")
    assert "in    163  out    161  late dropped 2" in out
    assert "no metrics yet" not in out


def test_a_vertex_without_metrics_is_not_printed_as_zero(monkeypatch, capsys):
    clock = iter(range(0, 1000, 5))
    monkeypatch.setattr(job_metrics.time, "monotonic", lambda: next(clock))
    out = run(monkeypatch, capsys, FakeFlink(empty_calls=10_000), wait="10")
    assert "no metrics yet (waited 10 s)" in out
    assert "in      0" not in out
