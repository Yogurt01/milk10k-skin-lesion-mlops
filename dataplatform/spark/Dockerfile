# syntax=docker/dockerfile:1
# Spark job image: official Spark 4.1.4 image (Scala 2.13, Java 17, the variant without the system Python), pinned by
# digest, plus the Iceberg runtime, the Iceberg AWS bundle (S3FileIO), the Iceberg GCP bundle (GCSFileIO), the Hadoop
# GCS connector (gs:// paths) and the PostgreSQL JDBC driver, each pinned by version and sha256.
# Python: the jobs run on CPython 3.12.14 installed by uv (uv image pinned by digest; uv checks the sha256 of the Python
# build it downloads) in the venv /opt/venv, which also holds the packages of requirements.txt (exported from
# ../uv.lock without the test group, every package hash-checked). PYSPARK_PYTHON and PYSPARK_DRIVER_PYTHON point
# Spark's driver and Python workers at that venv. uv is only mounted while building and never left in the image.
# Two targets: `runtime` (the job image: no test tools) and `test` (runtime plus pytest from requirements-test.txt,
# hashed). Versions and sources: ../docs/versions.md.
# Build context: the dataplatform folder (see ../.dockerignore, an allowlist). The job code is copied in as the last
# layer, so the same image runs a job from Airflow (DockerOperator now, KubernetesPodOperator on GKE) without any
# mount of the checkout; the make targets still mount the working tree over /opt/dataplatform/* (compose.yaml).
FROM ghcr.io/astral-sh/uv@sha256:e85be844203885286c60ffad8a858d48afb6c5a5c237ca0e67f12e74b8f174b1 AS uv

FROM spark@sha256:79ad1cae2e24519eed7409eb40bf7e2ef67dcde5a2fd14bf15ea076ed1f3c597 AS runtime

ARG MAVEN=https://repo1.maven.org/maven2
ARG PYTHON_VERSION=3.12.14

USER root

# --chmod sets the mode in the same layer (a later chmod would copy every jar into a second layer).
ADD --chmod=0644 --checksum=sha256:3123c3798af642dd537230923548e013ef41cc28b6626e5225808cf5670a0f82 \
    ${MAVEN}/org/apache/iceberg/iceberg-spark-runtime-4.1_2.13/1.12.0/iceberg-spark-runtime-4.1_2.13-1.12.0.jar /opt/spark/jars/
ADD --chmod=0644 --checksum=sha256:dd7e49ffa4ac9b215bed846581991259e3aec9bb2fa08d6cec029c46cd66d957 \
    ${MAVEN}/org/apache/iceberg/iceberg-aws-bundle/1.12.0/iceberg-aws-bundle-1.12.0.jar /opt/spark/jars/
ADD --chmod=0644 --checksum=sha256:8ca80292913a5868ccad3d87dc9b1f27aedfe25dd90ec1bcf2b0cc98cf5ee286 \
    ${MAVEN}/org/apache/iceberg/iceberg-gcp-bundle/1.12.0/iceberg-gcp-bundle-1.12.0.jar /opt/spark/jars/
ADD --chmod=0644 --checksum=sha256:9dbbe8f0c97cf4b39a23f16960ff9e1c1bfd2a3fa3d7a0e22a31ab44450fad38 \
    ${MAVEN}/com/google/cloud/bigdataoss/gcs-connector/4.0.12/gcs-connector-4.0.12-shaded.jar /opt/spark/jars/
ADD --chmod=0644 --checksum=sha256:9776fca62dfc84f312d5c1aff9791f6f3cf56d518a8eca4a3a8dca7a95ef8881 \
    ${MAVEN}/org/postgresql/postgresql/42.7.15/postgresql-42.7.15.jar /opt/spark/jars/

# Install the pinned Python, create the venv, install the hashed requirements; uv is a build mount only.
# The managed CPython ships pip, whose vendored certifi the image scan flags; nothing here uses pip (uv installs
# everything, the venv has none), so it is removed.
ENV UV_PYTHON_INSTALL_DIR=/opt/python UV_NO_CACHE=1 UV_PYTHON_PREFERENCE=only-managed
RUN --mount=from=uv,source=/uv,target=/usr/local/bin/uv \
    --mount=type=bind,source=spark/requirements.txt,target=/tmp/requirements.txt \
    uv python install ${PYTHON_VERSION} \
    && uv venv --python ${PYTHON_VERSION} /opt/venv \
    && uv pip install --python /opt/venv/bin/python --require-hashes --no-deps -r /tmp/requirements.txt \
    && rm -rf /opt/python/cpython-${PYTHON_VERSION}-*/lib/python3.12/site-packages/pip /opt/python/cpython-${PYTHON_VERSION}-*/lib/python3.12/site-packages/pip-*.dist-info /opt/python/cpython-${PYTHON_VERSION}-*/bin/pip* \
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

# Test image: the runtime image plus pytest and its dependencies (hashed); make test-image runs the tests here.
FROM runtime AS test
USER root
RUN --mount=from=uv,source=/uv,target=/usr/local/bin/uv \
    --mount=type=bind,source=spark/requirements-test.txt,target=/tmp/requirements-test.txt \
    uv pip install --python /opt/venv/bin/python --require-hashes --no-deps -r /tmp/requirements-test.txt \
    && chmod -R a+rX /opt/venv
USER spark

