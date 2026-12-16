#!/usr/bin/env bash
# Read-only role for Spark (JDBC reads of schema clinic). Runs once, on an empty volume, after 01-schema.sql.
# Name and password come from the container environment (CLINIC_READER_USER / CLINIC_READER_PASSWORD, set from
# dataplatform/.env); psql reads them with \getenv, so they never appear on a command line or in a file.
set -euo pipefail

if [[ -z "${CLINIC_READER_USER:-}" || -z "${CLINIC_READER_PASSWORD:-}" ]]; then
    echo "CLINIC_READER_USER and CLINIC_READER_PASSWORD must be set (dataplatform/.env)" >&2
    exit 1
fi

psql -v ON_ERROR_STOP=1 --quiet --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" <<'SQL'
\getenv reader_user CLINIC_READER_USER
\getenv reader_password CLINIC_READER_PASSWORD
CREATE ROLE :"reader_user" LOGIN PASSWORD :'reader_password';
REVOKE ALL ON DATABASE clinic FROM PUBLIC;
GRANT CONNECT ON DATABASE clinic TO :"reader_user";
GRANT USAGE ON SCHEMA clinic TO :"reader_user";
GRANT SELECT ON ALL TABLES IN SCHEMA clinic TO :"reader_user";
ALTER DEFAULT PRIVILEGES IN SCHEMA clinic GRANT SELECT ON TABLES TO :"reader_user";
SQL
echo "read-only role created"
