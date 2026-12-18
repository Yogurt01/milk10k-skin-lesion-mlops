# syntax=docker/dockerfile:1
# Flink image of the stream stage: official Flink 2.3.1 image (Scala 2.12, Java 17), pinned by digest, plus the Kafka
# SQL connector and the Avro + Confluent-registry SQL format (each pinned by version and sha256), and CPython 3.12.14
# (uv, sha256-checked build) in the venv /opt/venv with PyFlink and the packages of requirements.txt (exported from
# uv.lock in this folder, every package hash-checked). The same image runs the JobManager, the TaskManager and the
# clinic writer. Stage `test` adds pytest (requirements-test.txt) for `make test-flink`; the runtime image has none.
# Versions and sources: ../docs/versions.md ("Stream stage").
FROM ghcr.io/astral-sh/uv@sha256:e85be844203885286c60ffad8a858d48afb6c5a5c237ca0e67f12e74b8f174b1 AS uv

FROM flink@sha256:d2241f443a23b2283a8e95286cc604f48a6d6e3d721157c65f758e49d321bf11 AS runtime

ARG MAVEN=https://repo1.maven.org/maven2/org/apache/flink
ARG PYTHON_VERSION=3.12.14

ADD --chown=flink:flink --chmod=0644 \
    --checksum=sha256:08630bfc4bf1e82cf8d65fbdb04a97967216fc44acd4215708f9a5256fd2928a \
    ${MAVEN}/flink-sql-connector-kafka/5.1.0-2.3/flink-sql-connector-kafka-5.1.0-2.3.jar /opt/flink/lib/
ADD --chown=flink:flink --chmod=0644 \
    --checksum=sha256:9a79c5ecbdaa172ad342e2fff9df5b2e123f05d847d7018884120312fa4f4018 \
    ${MAVEN}/flink-sql-avro-confluent-registry/2.3.1/flink-sql-avro-confluent-registry-2.3.1.jar /opt/flink/lib/

# The base image builds as user flink; installing Python needs root, the image runs as flink again.
USER root
COPY --from=uv /uv /usr/local/bin/uv
COPY requirements.txt /tmp/requirements.txt
ENV UV_PYTHON_INSTALL_DIR=/opt/python UV_NO_CACHE=1 UV_PYTHON_PREFERENCE=only-managed
RUN uv python install ${PYTHON_VERSION} \
    && uv venv --python ${PYTHON_VERSION} /opt/venv \
    && uv pip install --python /opt/venv/bin/python --require-hashes --no-deps -r /tmp/requirements.txt \
    && rm /tmp/requirements.txt \
    && chmod -R a+rX /opt/python /opt/venv \
    && install -d -o flink -g flink /flink-data
ENV PATH=/opt/venv/bin:${PATH} \
    PYTHONDONTWRITEBYTECODE=1

FROM runtime AS test
COPY requirements-test.txt /tmp/requirements-test.txt
RUN uv pip install --python /opt/venv/bin/python --require-hashes --no-deps -r /tmp/requirements-test.txt \
    && rm /tmp/requirements-test.txt /usr/local/bin/uv
USER flink

FROM runtime
RUN rm /usr/local/bin/uv
USER flink
