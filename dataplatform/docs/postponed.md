# Not done yet

What is planned or started but not finished, with the reason. The last column says where the item matters in the next phase of the course project, where it does.

## Extensions

| Item | State | Reason | Next phase |
|---|---|---|---|
| Enforced image scan in Jenkins | `SCAN_FAIL_ON=critical` is set in the stage and passed locally; the Jenkins run waits for the push | the job builds the pushed branch; five accepted findings expire after 90 days and need a re-check then ([image-scan.md](image-scan.md#fixes)) | the scan covers the images a serving or training step would add |
| OpenLineage and Marquez | not started | kept in the backlog to stay within the time box; the training-set lineage in MLflow covers the lineage the model needs ([training-set-lineage.md](training-set-lineage.md)) | lineage of a training pipeline's runs |
| Spark batch inference and embeddings with the main project's ONNX model | not started | kept in the backlog to stay within the time box | embeddings as an input of a training pipeline |
| `lake_maintenance` DAG (daily push-table compaction) | designed, not built | not needed for the demos: `stop-freshen` runs `feast-compact`, which does the same ([gke-design.md](gke-design.md)) | a long-running online store on the cluster |
| Copy of the pinned third-party images in Artifact Registry | not done | kept as an option after an upstream Debezium digest was deleted; the pin now carries the tag as well ([versions.md](versions.md)) | |
| Alert rule on the drift PSI | not done | the dashboard shows PSI; the main project's alert rules were left unchanged ([drift-view.md](drift-view.md)) | an event-driven reaction to drift |
| Hand-drawn overview diagram | optional | the Mermaid overview is in place; a hand-drawn version would only change the drawing ([diagrams/README.md](diagrams/README.md)) | |

## Multi-source

| Item | State | Reason | Next phase |
|---|---|---|---|
| Derm7pt and PH2 adapters | not built | Derm7pt is excluded by its licence (CC BY-NC-ND 4.0) and PH2 waits until its terms can be read on a primary page ([sources.md](sources.md)); the ISIC sources are built ([multi-source.md](multi-source.md)) | |
| Fitzpatrick17k and SCIN | backlog | outside the time box; their terms are recorded in [sources.md](sources.md) | more skin types for an evaluation by Fitzpatrick type |
| Reading each image once in the statistics and hash jobs on GKE | validated locally only | each chunk is now computed once before the merge (`source_once`); locally it halves the images processed per chunk, but the statistics and hash manifests keep the earlier image until a GKE run checks it ([gke-runbook.md](gke-runbook.md#plan-for-session-10)) | the next full-set run of those jobs |
| Several pairs of one lesion in the online pair view | documented, not changed | the pair table keys a pair by lesion and clinical image, and 11 `isic_other` lesions have 2 to 7 pairs; the Feast view `lesion_pair_features` keeps the entity `lesion`, so its online store holds one pair per lesion ([multi-source.md](multi-source.md#gold-feast-and-the-data-cards)) | a serving lookup by lesion must choose the pair, or the view must be keyed by pair |
| Precision of the near-duplicate candidates beyond the labelled sample | measured on 30 cross-source pairs within 1 bit only | none of the 30 was the same image, so the candidates are for review and no image is removed; pairs within one source and at 2-3 bits are not labelled ([multi-source.md](multi-source.md#dedup)) | a split by lesion or patient must not rely on dHash alone |
| MILK10k archive files against the MILK10k folder | 100 of 11,438 compared | the 100 are identical in sha256, size, quality and pixels; the rest were not downloaded to stay within the time box ([multi-source.md](multi-source.md#not-done)) | |
| Billing of the later GKE sessions | estimated | the billed total covers the earlier sessions; the later ones are estimates until the billing report is read ([gke-sessions.md](gke-sessions.md)) | |

The versioned Parquet export of the multi-source gold, with its manifest of roles per column, is the input prepared for a training pipeline ([multi-source.md](multi-source.md#gold-feast-and-the-data-cards)).
