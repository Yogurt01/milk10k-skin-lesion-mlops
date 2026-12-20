# syntax=docker/dockerfile:1
# Spark job image: official Spark 4.1.4 image (Scala 2.13, Java 17), pinned by digest, plus the Iceberg runtime,
# the Iceberg AWS bundle (S3FileIO) and the PostgreSQL JDBC driver, each pinned by version and sha256.
# Python: the base image's Python 3.10 is end-of-life, so the jobs run on CPython 3.12.14 installed by uv (uv image
# pinned by digest; uv checks the sha256 of the Python build it downloads) in the venv /opt/venv, which also holds
# the packages of requirements.txt (exported from ../uv.lock, every package hash-checked). PYSPARK_PYTHON and
# PYSPARK_DRIVER_PYTHON point Spark's driver and Python workers at that venv. Versions and sources: ../docs/versions.md.
# Build context: the dataplatform folder (see ../.dockerignore, an allowlist). The job code is copied in as the last
# layer, so the same image runs a job from Airflow (DockerOperator now, KubernetesPodOperator on GKE) without any
# mount of the checkout; the make targets still mount the working tree over /opt/dataplatform/* (compose.yaml).
FROM ghcr.io/astral-sh/uv@sha256:e85be844203885286c60ffad8a858d48afb6c5a5c237ca0e67f12e74b8f174b1 AS uv

FROM spark@sha256:040e86d283e691901993de44750ba6a37226272f6c551700b4e6a7389959e52f

ARG MAVEN=https://repo1.maven.org/maven2
ARG PYTHON_VERSION=3.12.14

USER root

ADD --checksum=sha256:3123c3798af642dd537230923548e013ef41cc28b6626e5225808cf5670a0f82 \
    ${MAVEN}/org/apache/iceberg/iceberg-spark-runtime-4.1_2.13/1.12.0/iceberg-spark-runtime-4.1_2.13-1.12.0.jar /opt/spark/jars/
ADD --checksum=sha256:dd7e49ffa4ac9b215bed846581991259e3aec9bb2fa08d6cec029c46cd66d957 \
    ${MAVEN}/org/apache/iceberg/iceberg-aws-bundle/1.12.0/iceberg-aws-bundle-1.12.0.jar /opt/spark/jars/
ADD --checksum=sha256:9776fca62dfc84f312d5c1aff9791f6f3cf56d518a8eca4a3a8dca7a95ef8881 \
    ${MAVEN}/org/postgresql/postgresql/42.7.15/postgresql-42.7.15.jar /opt/spark/jars/
RUN chmod 0644 /opt/spark/jars/iceberg-spark-runtime-4.1_2.13-1.12.0.jar \
        /opt/spark/jars/iceberg-aws-bundle-1.12.0.jar \
        /opt/spark/jars/postgresql-42.7.15.jar

# uv is used only while building: install the pinned Python, create the venv, install the hashed requirements.
COPY --from=uv /uv /usr/local/bin/uv
COPY spark/requirements.txt /tmp/requirements.txt
ENV UV_PYTHON_INSTALL_DIR=/opt/python UV_NO_CACHE=1 UV_PYTHON_PREFERENCE=only-managed
RUN uv python install ${PYTHON_VERSION} \
    && uv venv --python ${PYTHON_VERSION} /opt/venv \
    && uv pip install --python /opt/venv/bin/python --require-hashes --no-deps -r /tmp/requirements.txt \
    && rm /tmp/requirements.txt /usr/local/bin/uv \
    && chmod -R a+rX /opt/python /opt/venv

ENV PATH=/opt/venv/bin:${PATH} \
    PYSPARK_PYTHON=/opt/venv/bin/python \
    PYSPARK_DRIVER_PYTHON=/opt/venv/bin/python \
    GX_ANALYTICS_ENABLED=False

COPY spark/conf/spark-defaults.conf spark/conf/log4j2.properties /opt/spark/conf/

# Job code (read-only for the job user). GIT_SHA is the commit the code comes from (make spark-image passes it, with
# "-dirty" when these folders have uncommitted changes); the image is also tagged with it (docs/orchestration-design.md).
COPY spark/jobs /opt/dataplatform/jobs
COPY quality /opt/dataplatform/quality
COPY ingest /opt/dataplatform/ingest
COPY reference /opt/dataplatform/reference
ARG GIT_SHA=unknown
LABEL org.opencontainers.image.revision=${GIT_SHA}
ENV DP_CODE_REVISION=${GIT_SHA}

USER spark
