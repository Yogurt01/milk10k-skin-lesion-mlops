#!/usr/bin/env bash
# Feast SQL registry: its own database feast_registry on catalog-db, owned by its own role (least privilege: LOGIN, no
# superuser, no CREATEDB or CREATEROLE, and no CONNECT on the Iceberg catalog database). Runs on an empty volume
# after 01-*.sql, and on a running database through `make feast-registry-setup` (idempotent; the password is reset
# to the value in .env). Name and password come from the container environment (FEAST_REGISTRY_DB_USER /
# FEAST_REGISTRY_DB_PASSWORD from dataplatform/.env); psql reads them with \getenv, so they never appear on a
# command line or in a file.
set -euo pipefail

if [[ -z "${FEAST_REGISTRY_DB_USER:-}" || -z "${FEAST_REGISTRY_DB_PASSWORD:-}" ]]; then
    echo "FEAST_REGISTRY_DB_USER and FEAST_REGISTRY_DB_PASSWORD not set: Feast registry database skipped" >&2
    exit 0  # the lake profile works without the feature store
fi

psql -v ON_ERROR_STOP=1 --quiet --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" <<'SQL'
\getenv feast_user FEAST_REGISTRY_DB_USER
\getenv feast_password FEAST_REGISTRY_DB_PASSWORD
SELECT format('CREATE ROLE %I LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE', :'feast_user')
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = :'feast_user') \gexec
ALTER ROLE :"feast_user" LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE PASSWORD :'feast_password';
SELECT format('CREATE DATABASE feast_registry OWNER %I', :'feast_user')
WHERE NOT EXISTS (SELECT 1 FROM pg_database WHERE datname = 'feast_registry') \gexec
REVOKE ALL ON DATABASE feast_registry FROM PUBLIC;
REVOKE CONNECT, TEMPORARY ON DATABASE iceberg_catalog FROM PUBLIC;
SQL
psql -v ON_ERROR_STOP=1 --quiet --username "$POSTGRES_USER" --dbname feast_registry <<'SQL'
\getenv feast_user FEAST_REGISTRY_DB_USER
REVOKE ALL ON SCHEMA public FROM PUBLIC;
ALTER SCHEMA public OWNER TO :"feast_user";
SQL
echo "Feast registry database ready (role and database feast_registry)"
