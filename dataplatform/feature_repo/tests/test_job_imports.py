"""Every script in jobs/ imports in the Feast image without the lake (make test-feast-imports; no service needed).

push_table.py imports the Spark jobs' lake_session from /opt/dataplatform/jobs, which only the image provides: the
working tree's feature_repo is mounted over the image's copy, the jobs folder is not.
"""

import ast
import importlib
import importlib.util
from pathlib import Path

import pytest

JOBS = Path(__file__).resolve().parent.parent / "jobs"
SCRIPTS = sorted(p.stem for p in JOBS.glob("*.py") if not p.stem.startswith("_"))


def test_push_table_imports_in_the_image():
    module = importlib.import_module("push_table")
    assert callable(module.lake_session)


@pytest.mark.parametrize("script", SCRIPTS)
def test_every_top_level_import_of_a_job_resolves(script):
    importlib.import_module("_repo")  # what each script does first: the repository and the Spark jobs on sys.path
    tree = ast.parse((JOBS / f"{script}.py").read_text())
    names = set()
    for node in tree.body:
        if isinstance(node, ast.Import):
            names.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            names.add(node.module.split(".")[0])
    missing = sorted(n for n in names - {"__future__"} if importlib.util.find_spec(n) is None)
    assert not missing, f"{script}.py: {missing}"
