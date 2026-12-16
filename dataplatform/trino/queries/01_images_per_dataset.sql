-- Saved query 1: images per dataset (bronze only; the lake.smoke schema is test-only and never queried here).
-- Run: make -C dataplatform query Q=01_images_per_dataset
SELECT
    dataset_id,
    source_dataset,
    count(*) AS images,
    count(DISTINCT lesion_id) AS lesions,
    count(patient_id) AS with_patient_id,
    CAST(sum(bytes) / 1e9 AS decimal(10, 3)) AS gigabytes,
    min(event_timestamp) AS released_at
FROM lake.bronze.isic_image_objects
GROUP BY dataset_id, source_dataset
ORDER BY dataset_id;
