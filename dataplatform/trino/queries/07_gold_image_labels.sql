-- Gold labels (not features): classes of the phase 1 model per HAM10000 class, after dedup.
SELECT diagnosis_milk11, diagnosis_ham7, count(*) AS images, count_if(is_malignant) AS malignant,
       min(event_timestamp) AS event_timestamp
FROM gold.image_labels
GROUP BY diagnosis_milk11, diagnosis_ham7
ORDER BY images DESC;
