-- Screenshot helper: partitions and files of bronze.isic_metadata (make -C dataplatform trino-check C=bronze_partitions).
SELECT partition, record_count, file_count, total_size
FROM lake.bronze."isic_metadata$partitions"
ORDER BY record_count DESC;
