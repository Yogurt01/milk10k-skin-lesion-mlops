"""The Feast image carries every Spark job module that the feature repository's scripts import."""

from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SPARK_JOBS = {p.stem for p in (ROOT / "spark" / "jobs").glob("*.py")}


def imported_spark_modules() -> set[str]:
    found = set()
    for script in (ROOT / "feature_repo").rglob("*.py"):
        for node in ast.walk(ast.parse(script.read_text())):
            if isinstance(node, ast.Import):
                found.update(a.name.split(".")[0] for a in node.names)
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                found.add(node.module.split(".")[0])
    return found & SPARK_JOBS


def test_the_feature_repo_imports_lake_session_and_the_source_gold_ddl():
    assert imported_spark_modules() == {"lake_session", "source_gold_ddl"}


def test_the_feast_image_copies_each_imported_spark_module():
    dockerfile = (ROOT / "feast" / "Dockerfile").read_text()
    ignore = (ROOT / "feast" / "Dockerfile.dockerignore").read_text().splitlines()
    for name in imported_spark_modules():
        assert f"COPY spark/jobs/{name}.py /opt/dataplatform/jobs/" in dockerfile
        assert f"!spark/jobs/{name}.py" in ignore
