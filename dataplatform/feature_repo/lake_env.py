"""PyIceberg settings for the lake catalog, from the same environment as the Spark jobs.

PyIceberg (the push target of the stream feature view, and the reads of its table) reads its catalog from
PYICEBERG_CATALOG__LAKE__* variables. They are built here from CATALOG_DB_USER / CATALOG_DB_PASSWORD and the S3
variables of the container, with URL quoting, so no credential is stored in the Feast registry or in a committed file.
Imported by the definitions (feast apply and feast plan) and by every script before it uses the store.
"""

from __future__ import annotations

import os
from urllib.parse import quote

CATALOG = "lake"
WAREHOUSE = "s3://lakehouse/warehouse"
CATALOG_DB = "catalog-db:5432/iceberg_catalog"


def configure(environ: os._Environ | dict = os.environ) -> None:
    """Set the PyIceberg variables of catalog `lake` (kept when already set)."""
    user, password = environ.get("CATALOG_DB_USER", ""), environ.get("CATALOG_DB_PASSWORD", "")
    prefix = f"PYICEBERG_CATALOG__{CATALOG.upper()}__"
    values = {
        "TYPE": "sql",
        "URI": f"postgresql+psycopg://{quote(user, safe='')}:{quote(password, safe='')}@{CATALOG_DB}",
        "WAREHOUSE": WAREHOUSE,
        "S3__ENDPOINT": environ.get("S3_ENDPOINT", "http://minio:9000"),
        "S3__ACCESS_KEY_ID": environ.get("AWS_ACCESS_KEY_ID", ""),
        "S3__SECRET_ACCESS_KEY": environ.get("AWS_SECRET_ACCESS_KEY", ""),
        "S3__REGION": environ.get("AWS_REGION", "us-east-1"),
        "S3__PATH_STYLE_ACCESS": "true",
    }
    for key, value in values.items():
        environ.setdefault(prefix + key, value)
    # The lake stores microseconds; pandas gives nanoseconds (the Feast image sets this too).
    environ.setdefault("PYICEBERG_DOWNCAST_NS_TIMESTAMP_TO_US_ON_WRITE", "true")


def catalog():
    """The lake catalog through PyIceberg (no JVM)."""
    from pyiceberg.catalog import load_catalog

    configure()
    return load_catalog(CATALOG)


def store(repo_path: str = "/opt/dataplatform/feature_repo"):
    from feast import FeatureStore

    configure()
    return FeatureStore(repo_path=repo_path)


configure()
