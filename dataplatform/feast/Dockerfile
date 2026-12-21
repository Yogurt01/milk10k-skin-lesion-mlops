# syntax=docker/dockerfile:1
# Feast image: the Spark job image (same Spark 4.1.4, Iceberg jars, catalog settings and Python 3.12 venv) plus the
# Feast packages of feast/requirements.txt (exported from ../uv.lock, group feast, every package hash-checked, the PyPI
# pyspark left out: Feast's Spark offline store uses the Spark install of the base image). Used by feast apply, the
# materialise task, the point-in-time tests and the freshen consumer (which never starts a JVM). The Spark job image
# itself is not changed. Build context: the dataplatform folder, filtered by feast/Dockerfile.dockerignore.
# Versions and sources: ../docs/versions.md.
ARG JOB_IMAGE=milk10k-data/spark:4.1.4-iceberg1.12.0-py3.12
FROM ghcr.io/astral-sh/uv@sha256:e85be844203885286c60ffad8a858d48afb6c5a5c237ca0e67f12e74b8f174b1 AS uv

FROM ${JOB_IMAGE}
USER root
COPY --from=uv /uv /usr/local/bin/uv
COPY feast/requirements.txt /tmp/requirements.txt
ENV UV_NO_CACHE=1
RUN uv pip install --python /opt/venv/bin/python --require-hashes --no-deps -r /tmp/requirements.txt \
    && rm /tmp/requirements.txt /usr/local/bin/uv \
    && chmod -R a+rX /opt/venv

# pyspark and py4j of the Spark install (spark-submit sets these itself; plain `python` needs them on the path).
# PyIceberg refuses nanosecond timestamps (pandas' default) unless it may downcast them; the lake stores microseconds.
ENV PYTHONPATH=/opt/spark/python/lib/pyspark.zip:/opt/spark/python/lib/py4j-0.10.9.9-src.zip \
    PYICEBERG_DOWNCAST_NS_TIMESTAMP_TO_US_ON_WRITE=true

COPY feature_repo /opt/dataplatform/feature_repo
ARG GIT_SHA=unknown
LABEL org.opencontainers.image.revision=${GIT_SHA}
ENV DP_FEAST_REVISION=${GIT_SHA}
WORKDIR /opt/dataplatform/feature_repo
USER spark
