-- Screenshot helper: Iceberg snapshots of the bronze tables (make -C dataplatform trino-check C=bronze_snapshots).
SELECT 'isic_image_objects' AS table_name, snapshot_id, committed_at, operation,
       summary['added-records'] AS added_records, summary['total-records'] AS total_records
FROM lake.bronze."isic_image_objects$snapshots"
UNION ALL
SELECT 'isic_metadata', snapshot_id, committed_at, operation,
       summary['added-records'], summary['total-records']
FROM lake.bronze."isic_metadata$snapshots"
ORDER BY table_name, committed_at;
