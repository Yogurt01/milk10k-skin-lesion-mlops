-- Entity key + event_timestamp convention (lake-design.md section 5) on every silver and gold table:
-- event_timestamp timestamp(6) with time zone NOT NULL, ingested_at, ingest_run_id, record_hash, and an entity key.
SELECT table_schema || '.' || table_name AS "table",
       max(CASE WHEN column_name = 'event_timestamp' THEN data_type END) AS event_timestamp_type,
       max(CASE WHEN column_name = 'event_timestamp' THEN is_nullable END) AS event_timestamp_nullable,
       array_join(array_agg(CASE WHEN column_name IN ('isic_id', 'lesion_id', 'patient_id') THEN column_name END), ',') AS entity_keys,
       count_if(column_name IN ('ingested_at', 'ingest_run_id', 'record_hash')) AS lineage_columns,
       count_if(column_name IN ('source_file', 'source_file_sha256', 'source_package_sha256')) AS per_file_columns
FROM information_schema.columns
WHERE table_catalog = 'lake' AND table_schema IN ('silver', 'gold')
GROUP BY table_schema, table_name
ORDER BY 1;
