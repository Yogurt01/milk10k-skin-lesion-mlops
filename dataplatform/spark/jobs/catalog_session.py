"""SparkSession for jobs that may use the full-set catalog `lakegcs` as well as `lake`.

Both catalogs share the JDBC catalog database (docs/gke-design.md §3.2), so both get the catalog database account
from CATALOG_DB_USER / CATALOG_DB_PASSWORD. The catalog settings of `lake` are in spark/conf/spark-defaults.conf;
those of `lakegcs` (warehouse on GCS, GCSFileIO) come from the SparkApplication (deploy/k8s/batch/full-*.yaml).
lake_session.py stays as it is: the Feast image copies it.
"""

from __future__ import annotations

import os

from lake_session import required_env
from pyspark.sql import SparkSession

CATALOGS = ("lake", "lakegcs")


def catalog_session(app_name: str, tables_or_namespaces: list[str]) -> SparkSession:
    """A session whose catalogs, named by the first part of each name, get the catalog database account."""
    catalogs = sorted({name.split(".")[0] for name in tables_or_namespaces})
    unknown = [c for c in catalogs if c not in CATALOGS]
    if unknown:
        raise SystemExit(f"unknown catalog {unknown}: use one of {CATALOGS}")
    builder = SparkSession.builder.appName(app_name)
    for catalog in catalogs:
        builder = builder.config(f"spark.sql.catalog.{catalog}.jdbc.user", required_env("CATALOG_DB_USER"))
        builder = builder.config(f"spark.sql.catalog.{catalog}.jdbc.password", required_env("CATALOG_DB_PASSWORD"))
    session = builder.getOrCreate()
    session.sparkContext.setLogLevel("WARN")
    seconds = float(os.environ.get("DP_WATCHDOG_SECONDS") or 0)  # set by the full-set SparkApplications
    if seconds > 0:
        from watchdog import spark_watchdog

        spark_watchdog(session, seconds)
    return session
