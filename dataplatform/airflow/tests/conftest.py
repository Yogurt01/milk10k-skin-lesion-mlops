"""DAG tests run in the Airflow test image without network (make test-dags); the DAG folder is importable like in
the scheduler, where Airflow puts it on sys.path."""

import sys
from pathlib import Path

DAGS = Path(__file__).resolve().parents[1] / "dags"
sys.path.insert(0, str(DAGS))
