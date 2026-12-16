-- Gold, entity patient (SYNTHETIC): distribution of lesions per patient, with the event_timestamp range.
SELECT n_lesions, count(*) AS patients, round(avg(n_visits), 2) AS avg_visits,
       min(event_timestamp) AS first_event, max(event_timestamp) AS last_event
FROM gold.patient_features
GROUP BY n_lesions
ORDER BY n_lesions;
