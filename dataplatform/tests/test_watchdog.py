"""The Spark drivers' no-progress rule (spark/jobs/watchdog.py), with a fake clock and status snapshots."""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "spark" / "jobs"))
import watchdog  # noqa: E402

RUNNING = ((7,), ((3,), 10))


def test_a_job_that_stops_finishing_tasks_is_stalled_after_the_limit():
    p = watchdog.Progress(180, now=0)
    assert not p.stalled(RUNNING, 10)
    assert not p.stalled(RUNNING, 189)
    assert p.stalled(RUNNING, 191)


def test_any_finished_task_or_new_stage_resets_the_clock():
    p = watchdog.Progress(180, now=0)
    p.stalled(RUNNING, 0)
    assert not p.stalled(((7,), ((3,), 11)), 170)
    assert not p.stalled(((7,), ((3,), 11)), 340)
    assert not p.stalled(((7,), ((4,), 11)), 400)


def test_work_on_the_driver_alone_never_counts():
    p = watchdog.Progress(180, now=0)
    for now in range(0, 2000, 100):
        assert not p.stalled(((), ((), 0)), now)


def test_watch_stops_with_exit_4():
    clock = iter(range(0, 10_000, 60))
    exits = []
    watchdog.watch(lambda: RUNNING, 180, clock=lambda: next(clock), sleep=lambda s: None, stop=exits.append)
    assert exits == [watchdog.STALLED]


def test_the_stop_line_names_the_active_stages(capsys):
    clock = iter(range(0, 10_000, 15))
    stages = [{"stage": 7, "name": "save at MERGE", "tasks": 1, "active": 1, "completed": 0}]
    watchdog.watch(
        lambda: RUNNING,
        180,
        clock=lambda: next(clock),
        sleep=lambda s: None,
        stop=lambda c: None,
        describe=lambda: stages,
    )
    line = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert line["exit"] == 4 and line["active_stages"] == stages


def test_bytes_written_count_as_progress():
    p = watchdog.Progress(600, now=0)
    for k, now in enumerate(range(0, 3000, 300)):  # no task finishes, but the stages write more bytes each time
        assert not p.stalled(((1,), ((3,), 0, 1000 * k)), now)
    assert not p.stalled(((1,), ((3,), 0, 9000)), 3300)
    assert p.stalled(((1,), ((3,), 0, 9000)), 3901)  # then 601 s with nothing new
