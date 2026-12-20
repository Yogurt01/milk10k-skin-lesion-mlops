"""Print one task attempt's log of the local Airflow (make airflow-log), one line per event, without the JSON."""

from __future__ import annotations

import json
import sys
from pathlib import Path

LOGS = Path("/opt/airflow/logs")


def main() -> int:
    dag_id, run_id, task_id, attempt = sys.argv[1:5]
    path = LOGS / f"dag_id={dag_id}" / f"run_id={run_id}" / f"task_id={task_id}" / f"attempt={attempt}.log"
    if not path.is_file():
        print(f"no log for {dag_id} / {run_id} / {task_id} / attempt {attempt}", file=sys.stderr)
        return 1
    for line in path.read_text().splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            print(line)
            continue
        print(f"{row.get('timestamp', '')[:19]} {row.get('level', '').upper():<7} {row.get('event', '')}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
