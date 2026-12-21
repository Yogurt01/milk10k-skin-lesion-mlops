"""Puts the feature repository and the Spark jobs' helpers on sys.path for the scripts in this folder."""

import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
for path in (str(REPO), "/opt/dataplatform/jobs"):
    if path not in sys.path:
        sys.path.insert(0, path)
