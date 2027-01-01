# syntax=docker/dockerfile:1
# Feast image: a Java 17 runtime (Eclipse Temurin JRE, the same build as the Flink image's base), the Spark 4.1.4
# install copied from the pinned Spark image (bin, jars, Python libraries; no R, examples or tests), the three lake jars
# of the job image (Iceberg runtime, Iceberg AWS bundle, PostgreSQL JDBC; pinned by version and sha256) and its catalog
# settings (../spark/conf), and CPython 3.12.14 (uv, sha256-checked build) in the venv /opt/venv with the packages of
# feast/requirements.txt (exported from ../uv.lock: the project's packages, group feast and pytest, every package
# hash-checked; the PyPI pyspark left out: Feast's Spark offline store uses the Spark install). Used by feast apply,
# the materialise task, the point-in-time tests and the freshen consumer (which never starts a JVM). It no longer
# builds on the Spark job image, so it carries neither the job code nor the system packages of that image, except the
# Spark job modules that feature_repo/jobs imports (lake_session.py for push_table.py; tests/test_feast_image.py checks).
# Build context: the dataplatform folder, filtered by feast/Dockerfile.dockerignore. Versions: ../docs/versions.md.
FROM ghcr.io/astral-sh/uv@sha256:e85be844203885286c60ffad8a858d48afb6c5a5c237ca0e67f12e74b8f174b1 AS uv
FROM spark@sha256:79ad1cae2e24519eed7409eb40bf7e2ef67dcde5a2fd14bf15ea076ed1f3c597 AS spark

FROM eclipse-temurin@sha256:f6a19c1962bad247c71c7a265ea3bd4798a09791fd09b5b43ef91cca6c70902e AS runtime

ARG MAVEN=https://repo1.maven.org/maven2
ARG PYTHON_VERSION=3.12.14

# User spark (uid 185) as in the Spark images: the reports folder's ACL and the job containers expect that uid.
RUN groupadd --system --gid=185 spark && useradd --system --uid=185 --gid=spark spark

COPY --from=spark /opt/spark/RELEASE /opt/spark/RELEASE
COPY --from=spark /opt/spark/bin /opt/spark/bin
COPY --from=spark /opt/spark/jars /opt/spark/jars
COPY --from=spark /opt/spark/python/lib /opt/spark/python/lib
ADD --chmod=0644 --checksum=sha256:3123c3798af642dd537230923548e013ef41cc28b6626e5225808cf5670a0f82 \
    ${MAVEN}/org/apache/iceberg/iceberg-spark-runtime-4.1_2.13/1.12.0/iceberg-spark-runtime-4.1_2.13-1.12.0.jar /opt/spark/jars/
ADD --chmod=0644 --checksum=sha256:dd7e49ffa4ac9b215bed846581991259e3aec9bb2fa08d6cec029c46cd66d957 \
    ${MAVEN}/org/apache/iceberg/iceberg-aws-bundle/1.12.0/iceberg-aws-bundle-1.12.0.jar /opt/spark/jars/
ADD --chmod=0644 --checksum=sha256:9776fca62dfc84f312d5c1aff9791f6f3cf56d518a8eca4a3a8dca7a95ef8881 \
    ${MAVEN}/org/postgresql/postgresql/42.7.15/postgresql-42.7.15.jar /opt/spark/jars/
COPY spark/conf/spark-defaults.conf spark/conf/log4j2.properties /opt/spark/conf/

# The managed CPython ships pip, whose vendored certifi the image scan flags; nothing here uses pip (uv installs
# everything, the venv has none), so it is removed.
ENV UV_PYTHON_INSTALL_DIR=/opt/python UV_NO_CACHE=1 UV_PYTHON_PREFERENCE=only-managed
RUN --mount=from=uv,source=/uv,target=/usr/local/bin/uv \
    --mount=type=bind,source=feast/requirements.txt,target=/tmp/requirements.txt \
    uv python install ${PYTHON_VERSION} \
    && uv venv --python ${PYTHON_VERSION} /opt/venv \
    && uv pip install --python /opt/venv/bin/python --require-hashes --no-deps -r /tmp/requirements.txt \
    && rm -rf /opt/python/cpython-${PYTHON_VERSION}-*/lib/python3.12/site-packages/pip /opt/python/cpython-${PYTHON_VERSION}-*/lib/python3.12/site-packages/pip-*.dist-info /opt/python/cpython-${PYTHON_VERSION}-*/bin/pip* \
    && chmod -R a+rX /opt/python /opt/venv

# pyspark and py4j of the Spark install (spark-submit sets these itself; plain `python` needs them on the path).
# PyIceberg refuses nanosecond timestamps (pandas' default) unless it may downcast them; the lake stores microseconds.
ENV PATH=/opt/venv/bin:/opt/spark/bin:${PATH} \
    SPARK_HOME=/opt/spark \
    PYSPARK_PYTHON=/opt/venv/bin/python \
    PYSPARK_DRIVER_PYTHON=/opt/venv/bin/python \
    PYTHONPATH=/opt/spark/python/lib/pyspark.zip:/opt/spark/python/lib/py4j-0.10.9.9-src.zip \
    PYICEBERG_DOWNCAST_NS_TIMESTAMP_TO_US_ON_WRITE=true \
    GX_ANALYTICS_ENABLED=False

COPY spark/jobs/lake_session.py /opt/dataplatform/jobs/
COPY spark/jobs/source_gold_ddl.py /opt/dataplatform/jobs/
COPY feature_repo /opt/dataplatform/feature_repo
ARG GIT_SHA=unknown
LABEL org.opencontainers.image.revision=${GIT_SHA}
ENV DP_FEAST_REVISION=${GIT_SHA}
WORKDIR /opt/dataplatform/feature_repo
USER spark
