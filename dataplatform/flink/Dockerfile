# syntax=docker/dockerfile:1
# Flink image of the stream stage: official Flink 2.3.1 image (Scala 2.12, Java 17), pinned by digest, plus the Kafka
# SQL connector and the Avro + Confluent-registry SQL format (each pinned by version and sha256), and CPython 3.12.14
# (uv, sha256-checked build) in the venv /opt/venv with PyFlink and the packages of requirements.txt (exported from
# uv.lock in this folder, every package hash-checked). The same image runs the JobManager, the TaskManager and the
# clinic writer. Versions and sources: ../docs/versions.md ("Stream stage").
#
# Multi-stage, to keep the runtime image small:
# - `assemble` starts from the Flink image, adds the jars and the venv (uv only as a build mount), and removes what the
#   jobs never load: the optional jars of /opt/flink/opt except flink-python (Python jobs), the SQL client and the S3
#   file system (checkpoints in MinIO on GKE; enabled there with ENABLE_BUILT_IN_PLUGINS), and the examples. PyFlink's
#   wheel carries a second copy of Flink's lib/ and opt/ jars; with FLINK_HOME=/opt/flink PyFlink uses the Flink
#   install, so those folders become links to it.
# - `runtime` copies that file system into one layer (a deletion in a later layer would not shrink the image) and sets
#   again the configuration of the Flink image (environment, user, entry point, ports).
# - the job code (jobs/) is the last layer of `runtime`.
# - `test` is the runtime image plus pytest (requirements-test.txt, hashed) for `make test-flink`.
FROM ghcr.io/astral-sh/uv@sha256:e85be844203885286c60ffad8a858d48afb6c5a5c237ca0e67f12e74b8f174b1 AS uv

FROM flink@sha256:d2241f443a23b2283a8e95286cc604f48a6d6e3d721157c65f758e49d321bf11 AS assemble

ARG MAVEN=https://repo1.maven.org/maven2/org/apache/flink
ARG PYTHON_VERSION=3.12.14

ADD --chown=flink:flink --chmod=0644 \
    --checksum=sha256:08630bfc4bf1e82cf8d65fbdb04a97967216fc44acd4215708f9a5256fd2928a \
    ${MAVEN}/flink-sql-connector-kafka/5.1.0-2.3/flink-sql-connector-kafka-5.1.0-2.3.jar /opt/flink/lib/
ADD --chown=flink:flink --chmod=0644 \
    --checksum=sha256:9a79c5ecbdaa172ad342e2fff9df5b2e123f05d847d7018884120312fa4f4018 \
    ${MAVEN}/flink-sql-avro-confluent-registry/2.3.1/flink-sql-avro-confluent-registry-2.3.1.jar /opt/flink/lib/

USER root
# The managed CPython ships pip, whose vendored certifi the image scan flags; nothing here uses pip (uv installs
# everything, the venv has none), so it is removed.
ENV UV_PYTHON_INSTALL_DIR=/opt/python UV_NO_CACHE=1 UV_PYTHON_PREFERENCE=only-managed
RUN --mount=from=uv,source=/uv,target=/usr/local/bin/uv \
    --mount=type=bind,source=requirements.txt,target=/tmp/requirements.txt \
    set -e; \
    uv python install ${PYTHON_VERSION}; \
    uv venv --python ${PYTHON_VERSION} /opt/venv; \
    uv pip install --python /opt/venv/bin/python --require-hashes --no-deps -r /tmp/requirements.txt; \
    rm -rf /opt/python/cpython-${PYTHON_VERSION}-*/lib/python3.12/site-packages/pip /opt/python/cpython-${PYTHON_VERSION}-*/lib/python3.12/site-packages/pip-*.dist-info /opt/python/cpython-${PYTHON_VERSION}-*/bin/pip*; \
    pyflink=/opt/venv/lib/python3.12/site-packages/pyflink; \
    rm -rf "$pyflink/lib" "$pyflink/opt"; \
    ln -s /opt/flink/lib "$pyflink/lib"; \
    ln -s /opt/flink/opt "$pyflink/opt"; \
    find /opt/flink/opt -maxdepth 1 -type f ! -name 'flink-python-2.3.1.jar' ! -name 'flink-sql-client-2.3.1.jar' \
        ! -name 'flink-s3-fs-hadoop-2.3.1.jar' -delete; \
    rm -rf /opt/flink/examples; \
    chmod -R a+rX /opt/python /opt/venv; \
    install -d -o flink -g flink /flink-data

FROM scratch AS runtime
COPY --from=assemble / /
ENV PATH=/opt/venv/bin:/opt/flink/bin:/opt/java/openjdk/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin \
    JAVA_HOME=/opt/java/openjdk \
    JAVA_VERSION=jdk-17.0.21.1+2 \
    LANG=en_US.UTF-8 LANGUAGE=en_US:en LC_ALL=en_US.UTF-8 \
    FLINK_HOME=/opt/flink \
    PYTHONDONTWRITEBYTECODE=1
WORKDIR /opt/flink
USER flink
EXPOSE 6123 8081
ENTRYPOINT ["/docker-entrypoint.sh"]
CMD ["help"]
# The job code, for application mode on GKE (the Compose services still mount the working tree over this folder).
COPY --chown=flink:flink jobs /opt/dataplatform/flink/jobs

FROM runtime AS test
USER root
RUN --mount=from=uv,source=/uv,target=/usr/local/bin/uv \
    --mount=type=bind,source=requirements-test.txt,target=/tmp/requirements-test.txt \
    uv pip install --python /opt/venv/bin/python --require-hashes --no-deps -r /tmp/requirements-test.txt
USER flink
