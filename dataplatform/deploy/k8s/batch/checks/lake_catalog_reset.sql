-- Remove the sample lake's catalog entries (catalog `lake`, tables under s3://lakehouse in MinIO) at the start of a
-- session. MinIO's volume is deleted at the end of every session, but the catalog database lives on the kept disk
-- dp-catalog, so its `lake` rows point to metadata files that no longer exist and every job on them would fail.
-- The full-set catalog `lakegcs` (tables on Cloud Storage, which persist) is not touched. One transaction; the row
-- counts before and after are printed. The catalog dump of the previous session keeps a copy of the removed rows.
\set ON_ERROR_STOP on
BEGIN;
SELECT 'before' AS step, catalog_name, count(*) AS tables FROM iceberg_tables GROUP BY catalog_name ORDER BY catalog_name;
DELETE FROM iceberg_tables WHERE catalog_name = 'lake' AND metadata_location LIKE 's3://lakehouse/%';
DELETE FROM iceberg_namespace_properties WHERE catalog_name = 'lake';
SELECT 'after' AS step, catalog_name, count(*) AS tables FROM iceberg_tables GROUP BY catalog_name ORDER BY catalog_name;
SELECT 'left in lake' AS step, count(*) AS tables FROM iceberg_tables WHERE catalog_name = 'lake';
COMMIT;
