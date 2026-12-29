-- Remove the sample lake's catalog entries (catalog `lake`, tables under s3://lakehouse in MinIO) at the start of a
-- session. MinIO's volume is deleted at the end of every session, but the catalog database lives on the kept disk
-- dp-catalog, so its `lake` rows point to metadata files that no longer exist and every job on them would fail.
-- The full-set catalog `lakegcs` (tables on Cloud Storage, which persist) is never touched. The catalog dump of the
-- previous session keeps a copy of the removed rows.
--
-- Without -v confirm=1 it only lists (read-only, rolled back). With -v confirm=1 -v expected=<n> it lists, then
-- deletes only if the rows to remove are exactly <n> `lake` tables, all in MinIO, and no `lakegcs` table is among
-- them; otherwise it raises an error and the transaction is rolled back. Metadata locations are not printed (the
-- `lakegcs` ones hold the bucket name).
\set ON_ERROR_STOP on
BEGIN;
SELECT catalog_name, table_namespace, table_name, metadata_location LIKE 's3://lakehouse/%' AS in_minio,
       CASE WHEN catalog_name = 'lake' AND metadata_location LIKE 's3://lakehouse/%' THEN 'remove' ELSE 'keep' END AS action
  FROM iceberg_tables ORDER BY catalog_name, table_namespace, table_name;
SELECT catalog_name, namespace, count(*) AS properties,
       CASE WHEN catalog_name = 'lake' THEN 'remove' ELSE 'keep' END AS action
  FROM iceberg_namespace_properties GROUP BY catalog_name, namespace ORDER BY catalog_name, namespace;
\if :{?confirm}
SELECT set_config('reset.expected', :'expected', true);
DO $$
DECLARE
  n_remove int := (SELECT count(*) FROM iceberg_tables WHERE catalog_name = 'lake' AND metadata_location LIKE 's3://lakehouse/%');
  n_lake int := (SELECT count(*) FROM iceberg_tables WHERE catalog_name = 'lake');
  expected int := current_setting('reset.expected')::int;
BEGIN
  IF n_remove <> expected OR n_lake <> n_remove THEN
    RAISE EXCEPTION 'reset guard: % lake tables in MinIO and % in lake, expected exactly %; nothing deleted',
      n_remove, n_lake, expected;
  END IF;
END $$;
DELETE FROM iceberg_tables WHERE catalog_name = 'lake' AND metadata_location LIKE 's3://lakehouse/%';
DELETE FROM iceberg_namespace_properties WHERE catalog_name = 'lake';
SELECT 'after' AS step, catalog_name, count(*) AS tables FROM iceberg_tables GROUP BY catalog_name ORDER BY catalog_name;
SELECT 'left in lake' AS step, count(*) AS tables FROM iceberg_tables WHERE catalog_name = 'lake';
COMMIT;
\else
SELECT 'list only: nothing deleted' AS step;
ROLLBACK;
\endif
