"""No-progress watchdog for the full-set Spark drivers (runbook step 14: no progress for 3 min means a hang).

Progress is any change in Spark's status tracker: the active jobs, the active stages, or the count of finished
tasks. While no Spark job is active (work on the driver alone), the clock does not run. Standard library only, so
the rule is tested on the host; spark_watchdog() wires it to a SparkSession.
"""

from __future__ import annotations

import json
import os
import threading
import time
from collections.abc import Callable, Hashable

STALLED = 4  # exit code, as in unpack_snapshot.py


class Progress:
    """Remembers the last change of a snapshot; stalled() once a job is active and nothing changed for long."""

    def __init__(self, seconds: float, now: float) -> None:
        self.seconds, self.last, self.changed_at = seconds, None, now

    def stalled(self, snapshot: tuple[tuple, Hashable], now: float) -> bool:
        active_jobs = snapshot[0]
        if snapshot != self.last or not active_jobs:
            self.last, self.changed_at = snapshot, now
            return False
        return now - self.changed_at > self.seconds


def watch(
    snapshot: Callable[[], tuple],
    seconds: float,
    clock=time.monotonic,
    sleep=time.sleep,
    stop=os._exit,
    describe: Callable[[], list] = list,
) -> None:
    """Stops the process with STALLED once nothing changed for `seconds`; the stop line names the active stages
    (describe(): their id, name and task counts), so a log at the default level shows where it hung."""
    progress = Progress(seconds, clock())
    while True:
        sleep(min(15.0, seconds / 4))
        if progress.stalled(snapshot(), clock()):
            line = {"watchdog": "no Spark progress", "idle_seconds": round(seconds), "exit": STALLED}
            print(json.dumps(line | {"active_stages": describe()}), flush=True)
            stop(STALLED)
            return


def spark_watchdog(spark, seconds: float) -> None:
    """Start the watchdog on the driver of `spark` (a daemon thread)."""
    tracker = spark.sparkContext.statusTracker()

    def snapshot() -> tuple:
        stages = sorted(tracker.getActiveStageIds())
        finished = 0
        for stage in stages:
            info = tracker.getStageInfo(stage)
            if info:
                finished += info.numCompletedTasks + info.numFailedTasks
        return tuple(sorted(tracker.getActiveJobsIds())), (tuple(stages), finished)

    def describe() -> list:
        out = []
        for stage in sorted(tracker.getActiveStageIds()):
            info = tracker.getStageInfo(stage)
            if info:
                out.append(
                    {
                        "stage": stage,
                        "name": info.name,
                        "tasks": info.numTasks,
                        "active": info.numActiveTasks,
                        "completed": info.numCompletedTasks,
                    }
                )
        return out

    threading.Thread(
        target=watch, args=(snapshot, seconds), kwargs={"describe": describe}, name="spark-watchdog", daemon=True
    ).start()
