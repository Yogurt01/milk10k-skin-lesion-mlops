-- Saved query 2: diagnosis distribution per dataset (bronze only). diagnosis_3 is empty for the vascular
-- lesions of the sample, so their diagnosis_2 text is shown instead.
-- Run: make -C dataplatform query Q=02_diagnosis_distribution
SELECT
    dataset_id,
    diagnosis_1,
    coalesce(diagnosis_3, diagnosis_2 || ' (no diagnosis_3)') AS diagnosis,
    count(*) AS images,
    CAST(100.0 * count(*) / sum(count(*)) OVER (PARTITION BY dataset_id) AS decimal(5, 2)) AS percent
FROM lake.bronze.isic_metadata
GROUP BY dataset_id, diagnosis_1, coalesce(diagnosis_3, diagnosis_2 || ' (no diagnosis_3)')
ORDER BY dataset_id, images DESC;
