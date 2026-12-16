#!/usr/bin/env bash
# One-shot MinIO setup for the lake profile, run by the minio-init service on the MinIO server image
# (it contains bash and mc). Creates the buckets, a policy limited to them and the non-root user that
# Trino, Spark and the ingest scripts use. Every step is idempotent, so the service can run on every `up`.
#
# Credentials come from the environment (dataplatform/.env through compose.yaml). None is passed on a
# command line: mc reads its targets from MC_HOST_<alias>, and the user's secret is given on stdin.
set -euo pipefail

: "${MINIO_ROOT_USER:?MINIO_ROOT_USER is not set (dataplatform/.env)}"
: "${MINIO_ROOT_PASSWORD:?MINIO_ROOT_PASSWORD is not set (dataplatform/.env)}"
: "${LAKE_S3_ACCESS_KEY:?LAKE_S3_ACCESS_KEY is not set (dataplatform/.env)}"
: "${LAKE_S3_SECRET_KEY:?LAKE_S3_SECRET_KEY is not set (dataplatform/.env)}"

ENDPOINT="minio:9000"
BUCKETS=(raw lakehouse)
POLICY=lake-readwrite
POLICY_FILE=/init/lake-policy.json

export MC_CONFIG_DIR=/tmp/mc
export MC_HOST_root="http://${MINIO_ROOT_USER}:${MINIO_ROOT_PASSWORD}@${ENDPOINT}"
export MC_HOST_lake="http://${LAKE_S3_ACCESS_KEY}:${LAKE_S3_SECRET_KEY}@${ENDPOINT}"

mc --quiet ready root

for bucket in "${BUCKETS[@]}"; do
  mc --quiet mb --ignore-existing "root/${bucket}"
done

mc --quiet admin policy create root "${POLICY}" "${POLICY_FILE}"

# Adds the user, or resets its secret to the value in .env if it exists.
printf '%s\n' "${LAKE_S3_SECRET_KEY}" | mc --quiet admin user add root "${LAKE_S3_ACCESS_KEY}" >/dev/null

# The image has no grep: match the JSON with a bash pattern.
user_info="$(mc --json admin user info root "${LAKE_S3_ACCESS_KEY}")"
if [[ "${user_info}" != *"\"policyName\":\"${POLICY}\""* ]]; then
  mc --quiet admin policy attach root "${POLICY}" --user "${LAKE_S3_ACCESS_KEY}"
fi

# Self-check with the new user: both buckets are readable.
for bucket in "${BUCKETS[@]}"; do
  mc --quiet ls "lake/${bucket}" >/dev/null
done

echo "minio-init: buckets ${BUCKETS[*]} ready; user ${LAKE_S3_ACCESS_KEY} has policy ${POLICY}"
