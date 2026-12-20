"""Exit-code contract of the GX gate (quality/run_checkpoint.py), as the DAG applies it.

0: every expectation passed, gold may run.
1: an expectation failed, a data problem: the task fails at once (no retry, retrying cannot fix data); gold is then
   upstream_failed and the run fails.
anything else (2 = the checkpoint could not run, 137 = killed, ...): an infrastructure problem: the task is retried.
"""

from __future__ import annotations

PASS = "pass"
DATA_FAILURE = "data_failure"
INFRA_ERROR = "infra_error"


def gate_outcome(exit_code: int) -> str:
    if exit_code == 0:
        return PASS
    if exit_code == 1:
        return DATA_FAILURE
    return INFRA_ERROR
