# syntax=docker/dockerfile:1
# Airflow image of the orchestration profile: the official slim 3.4.1 image (Python 3.12), pinned by digest, plus the
# Docker provider (DockerOperator) and the PostgreSQL provider (metadata database driver). Installed with the official
# constraints file of Airflow 3.4.1 / Python 3.12 (constraints-3.12.txt, sha256 checked by `make check-lock`), so every
# package is at the version Airflow's own CI tested with these providers. No job code and no Spark here: the tasks
# start job containers from the Spark job image. Versions and sources: ../docs/versions.md.
FROM apache/airflow@sha256:905da62be50f8121ff4ee61efd567bf196ac575dd86f5fce487fdb53ef06f4f8 AS runtime

# The newest slim 3.4.1 base still has linux-libc-dev 6.12.121 (CVE-2026-146371, fixed in 6.12.123-1), and no newer
# Airflow release exists. The base image's own Debian repository has the patched package: upgrade only that one, pinned.
USER root
RUN apt-get update \
    && apt-get install -y --no-install-recommends --only-upgrade "linux-libc-dev=6.12.124-1+deb13u0+dhi0" \
    && apt-get clean && rm -rf /var/lib/apt/lists/*
USER 50000

COPY constraints-3.12.txt /opt/airflow-constraints/constraints-3.12.txt
# The image's virtualenv (.local in the airflow user's home, VIRTUAL_ENV) is the install target; apache-airflow is named so that
# the core can never move. `uv pip check` fails the build on any inconsistent dependency.
RUN uv pip install --no-cache \
        "apache-airflow==3.4.1" \
        "apache-airflow-providers-docker==4.6.1" \
        "apache-airflow-providers-postgres==7.1.2" \
        --constraint /opt/airflow-constraints/constraints-3.12.txt \
    && uv pip check
# Folder of the SimpleAuthManager password file (volume airflow-auth): created here as the airflow user, so the
# new named volume takes its owner and mode, and only airflow can read it.
RUN install -d -m 700 /opt/airflow/auth

# Test stage (make airflow-test-image / test-dags): pytest pinned with hashes, resolved against the same constraints.
FROM runtime AS test
COPY requirements-test.txt /tmp/requirements-test.txt
RUN uv pip install --no-cache --require-hashes -r /tmp/requirements-test.txt \
    --constraint /opt/airflow-constraints/constraints-3.12.txt

# Kubernetes target (the GKE image, built by Cloud Build): the runtime image plus the cncf-kubernetes provider of the
# same constraints file (KubernetesPodOperator for DP_RUNNER=kubernetes) and the DAGs baked in. Locally only as the base
# of kubernetes-test.
FROM runtime AS kubernetes
RUN uv pip install --no-cache \
        "apache-airflow==3.4.1" \
        "apache-airflow-providers-cncf-kubernetes==12.0.0" \
        --constraint /opt/airflow-constraints/constraints-3.12.txt \
    && uv pip check
COPY --chown=airflow:0 dags /opt/airflow/dags

# Tests of the Kubernetes runner (make test-dags-kubernetes): the kubernetes target plus the same hashed pytest set.
FROM kubernetes AS kubernetes-test
COPY requirements-test.txt /tmp/requirements-test.txt
RUN uv pip install --no-cache --require-hashes -r /tmp/requirements-test.txt \
    --constraint /opt/airflow-constraints/constraints-3.12.txt

FROM runtime
