#!/usr/bin/env bash
# Logical replication for Debezium (docs/stream-design.md, section 2). Idempotent: runs once on an empty volume (after
# 01-schema.sql and 02-reader-role.sh) and again through `make -C dataplatform cdc-setup` on an existing volume.
# - role CLINIC_CDC_USER: LOGIN REPLICATION, no superuser, SELECT on the four published tables only;
# - publication clinic_cdc, created here by the schema owner (the connector runs with publication.autocreate.mode=disabled);
# - REPLICA IDENTITY FULL: with DEFAULT (primary key only) a delete reaches the flattened event stream with the key
#   and placeholder values for every other column (patient_id "", visit_at 1970-01-01), so FULL is needed for deletes
#   (updates were complete with DEFAULT; checked 2026-12-19, docs/stream-design.md section 2).
# Name and password come from the container environment (set from dataplatform/.env); psql reads them with \getenv,
# so they never appear on a command line or in a file. The replication slot is created by the connector.
set -euo pipefail

if [[ -z "${CLINIC_CDC_USER:-}" || -z "${CLINIC_CDC_PASSWORD:-}" ]]; then
    echo "CLINIC_CDC_USER and CLINIC_CDC_PASSWORD must be set (dataplatform/.env)" >&2
    exit 1
fi

psql -v ON_ERROR_STOP=1 --quiet --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" <<'SQL'
\getenv cdc_user CLINIC_CDC_USER
\getenv cdc_password CLINIC_CDC_PASSWORD
SELECT format('CREATE ROLE %I', :'cdc_user') WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = :'cdc_user') \gexec
SELECT format('ALTER ROLE %I WITH LOGIN REPLICATION NOSUPERUSER NOCREATEDB NOCREATEROLE PASSWORD %L',
              :'cdc_user', :'cdc_password') \gexec
GRANT CONNECT ON DATABASE clinic TO :"cdc_user";
GRANT USAGE ON SCHEMA clinic TO :"cdc_user";
GRANT SELECT ON clinic.patients, clinic.lesions, clinic.visits, clinic.lesion_observations TO :"cdc_user";

ALTER TABLE clinic.patients REPLICA IDENTITY FULL;
ALTER TABLE clinic.lesions REPLICA IDENTITY FULL;
ALTER TABLE clinic.visits REPLICA IDENTITY FULL;
ALTER TABLE clinic.lesion_observations REPLICA IDENTITY FULL;

SELECT 'CREATE PUBLICATION clinic_cdc FOR TABLE clinic.patients, clinic.lesions, clinic.visits, clinic.lesion_observations'
 WHERE NOT EXISTS (SELECT 1 FROM pg_publication WHERE pubname = 'clinic_cdc') \gexec
SQL
echo "CDC role, grants and publication clinic_cdc in place"
