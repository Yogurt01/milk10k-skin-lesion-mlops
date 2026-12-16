-- Saved query 3: licences per dataset (bronze only). CC-BY-NC means non-commercial use only; wherever the data
-- are shown, cite them as in dataplatform/docs/isic2018-citation.md (the per-image attribution is kept as data).
-- Run: make -C dataplatform query Q=03_licence_summary
SELECT
    dataset_id,
    licence,
    licence_level,
    attribution,
    count(*) AS images,
    CAST(sum(bytes) / 1e9 AS decimal(10, 3)) AS gigabytes
FROM lake.bronze.isic_image_objects
GROUP BY dataset_id, licence, licence_level, attribution
ORDER BY dataset_id, images DESC;
