-- Gold, entity lesion: lesions with the most images (lesion_id + event_timestamp).
SELECT lesion_id, event_timestamp, patient_id, site, n_images, n_observations, n_visits, max_diameter_mm,
       days_followed, round(avg_luminance_mean, 1) AS avg_luminance_mean, n_metadata_conflicts
FROM gold.lesion_features
ORDER BY n_images DESC, lesion_id
LIMIT 5;
