-- Snapshot count and current snapshot of every silver and gold table (idempotency check: compare before/after a re-run).
SELECT 'silver.isic_images' AS "table", count(*) AS snapshots, max_by(snapshot_id, committed_at) AS current_snapshot FROM silver."isic_images$snapshots"
UNION ALL
SELECT 'silver.isic_image_duplicates' AS "table", count(*) AS snapshots, max_by(snapshot_id, committed_at) AS current_snapshot FROM silver."isic_image_duplicates$snapshots"
UNION ALL
SELECT 'silver.clinic_observations' AS "table", count(*) AS snapshots, max_by(snapshot_id, committed_at) AS current_snapshot FROM silver."clinic_observations$snapshots"
UNION ALL
SELECT 'silver.image_clinical' AS "table", count(*) AS snapshots, max_by(snapshot_id, committed_at) AS current_snapshot FROM silver."image_clinical$snapshots"
UNION ALL
SELECT 'silver.image_stats' AS "table", count(*) AS snapshots, max_by(snapshot_id, committed_at) AS current_snapshot FROM silver."image_stats$snapshots"
UNION ALL
SELECT 'gold.image_features' AS "table", count(*) AS snapshots, max_by(snapshot_id, committed_at) AS current_snapshot FROM gold."image_features$snapshots"
UNION ALL
SELECT 'gold.lesion_features' AS "table", count(*) AS snapshots, max_by(snapshot_id, committed_at) AS current_snapshot FROM gold."lesion_features$snapshots"
UNION ALL
SELECT 'gold.patient_features' AS "table", count(*) AS snapshots, max_by(snapshot_id, committed_at) AS current_snapshot FROM gold."patient_features$snapshots"
UNION ALL
SELECT 'gold.image_labels' AS "table", count(*) AS snapshots, max_by(snapshot_id, committed_at) AS current_snapshot FROM gold."image_labels$snapshots"
ORDER BY 1;
