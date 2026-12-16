-- Gold, entity image: latest feature row of five images (isic_id + event_timestamp), with image statistics and the
-- SYNTHETIC clinic observation. ISIC-derived values CC-BY-NC; clinic values synthetic, no medical signal.
SELECT isic_id, event_timestamp, lesion_id, patient_id, age_approx, sex, anatom_site_general,
       round(luminance_mean, 1) AS luminance_mean, round(sharpness, 1) AS sharpness, diameter_mm, fitzpatrick_skin_type
FROM gold.image_features
ORDER BY isic_id
LIMIT 5;
