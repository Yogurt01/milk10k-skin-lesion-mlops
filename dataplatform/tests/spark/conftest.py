"""Spark tests run only in the job image (Java 17, Spark 4.1.4, Iceberg jars): `make -C dataplatform test-image`.

On the host they are skipped (the host has no supported Java for Spark 4.1). The session uses a local Hadoop
Iceberg catalog named `lake` in a temp folder: no MinIO, no catalog database, nothing outside the test.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

IN_IMAGE = Path("/opt/spark/jars/iceberg-spark-runtime-4.1_2.13-1.12.0.jar").is_file()
ROOT = Path(__file__).resolve().parents[2]


def pytest_collection_modifyitems(config, items):
    if IN_IMAGE:
        return
    skip = pytest.mark.skip(reason="Spark tests run in the job image: make -C dataplatform test-image")
    for item in items:
        if "tests/spark/" in str(item.fspath).replace("\\", "/"):
            item.add_marker(skip)


@pytest.fixture(scope="session")
def spark(tmp_path_factory):
    if not IN_IMAGE:
        pytest.skip("not in the job image")
    sys.path.insert(0, str(ROOT / "spark" / "jobs"))
    from pyspark.sql import SparkSession

    warehouse = tmp_path_factory.mktemp("warehouse")
    session = (
        SparkSession.builder.master("local[2]")
        .appName("dataplatform-tests")
        .config("spark.ui.enabled", "false")
        .config("spark.sql.session.timeZone", "UTC")
        .config("spark.sql.shuffle.partitions", "4")
        .config("spark.sql.extensions", "org.apache.iceberg.spark.extensions.IcebergSparkSessionExtensions")
        .config("spark.sql.catalog.lake", "org.apache.iceberg.spark.SparkCatalog")
        .config("spark.sql.catalog.lake.type", "hadoop")
        .config("spark.sql.catalog.lake.warehouse", f"file://{warehouse}")
        .config("spark.sql.catalog.lake.io-impl", "org.apache.iceberg.hadoop.HadoopFileIO")
        .config("spark.sql.catalog.lake.uri", "")
        .config("spark.sql.defaultCatalog", "lake")
        .getOrCreate()
    )
    yield session
    session.stop()
