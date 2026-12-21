"""Point-in-time tests in the Feast image against the lake (make test-feast; features profile up, gold built)."""

import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
for path in (str(REPO), str(REPO / "jobs")):
    if path not in sys.path:
        sys.path.insert(0, path)
