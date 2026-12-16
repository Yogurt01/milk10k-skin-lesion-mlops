"""SparkSession for the lake catalog, with the catalog database account read from the environment.

Everything that is not a secret is in spark/conf/spark-defaults.conf. The catalog database account comes from
CATALOG_DB_USER / CATALOG_DB_PASSWORD (dataplatform/.env through compose.yaml), so it never appears on a
command line or in a committed file. S3 keys are read by the AWS SDK from AWS_ACCESS_KEY_ID / AWS_SECRET_ACCESS_KEY.
"""

from __future__ import annotations

import os

from pyspark.sql import SparkSession


def required_env(name: str) -> str:
    value = os.environ.get(name, "")
    if not value:
        raise SystemExit(f"{name} is not set: add it to dataplatform/.env (see .env.example)")
    return value


def lake_session(app_name: str) -> SparkSession:
    session = (
        SparkSession.builder.appName(app_name)
        .config("spark.sql.catalog.lake.jdbc.user", required_env("CATALOG_DB_USER"))
        .config("spark.sql.catalog.lake.jdbc.password", required_env("CATALOG_DB_PASSWORD"))
        .getOrCreate()
    )
    session.sparkContext.setLogLevel("WARN")
    return session
