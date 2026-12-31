# Not done yet

What is planned or started but not finished, with the reason. The multi-source work is still to come; its unfinished parts will be added here with their reasons.

| Item | State | Reason |
|---|---|---|
| Trivy stage in Jenkins | the scan runs by hand (`make -C dataplatform scan-images`); the Jenkins stage is written but has not run | it runs on the first Jenkins build after this branch is pushed. Enforcement (`SCAN_FAIL_ON=critical`) stays off until that build, by choice ([image-scan.md](image-scan.md)) |
| OpenLineage and Marquez | not started | kept in the backlog to stay within the time box; the training-set lineage in MLflow covers the lineage the model needs ([training-set-lineage.md](training-set-lineage.md)) |
| Spark batch inference and embeddings with the main project's ONNX model | not started | kept in the backlog to stay within the time box |
| Image statistics and gold on the full set (GKE) | not run | optional; the full set went through bronze and silver on GKE, and the sample runs the whole path ([gke-sessions.md](gke-sessions.md)) |
| `lake_maintenance` DAG (daily push-table compaction) | designed, not built | not needed for the demos: `stop-freshen` runs `feast-compact`, which does the same ([gke-design.md](gke-design.md)) |
| Copy of the pinned third-party images in Artifact Registry | not done | kept as an option after an upstream Debezium digest was deleted; the pin now carries the tag as well ([versions.md](versions.md)) |
| Alert rule on the drift PSI | not done | the dashboard shows PSI; the main project's alert rules were left unchanged ([drift-view.md](drift-view.md)) |
| Hand-drawn overview diagram | optional | the Mermaid overview is in place; a hand-drawn version would only change the drawing ([diagrams/README.md](diagrams/README.md)) |
| Derm7pt and PH2 adapters | not built | Derm7pt is excluded by its licence (CC BY-NC-ND 4.0) and PH2 waits until its terms can be read on a primary page ([sources.md](sources.md)); the ISIC sources are built ([multi-source.md](multi-source.md)) |
| Multi-source dedup, near-duplicate sample and gold on the full set (GKE) | postponed | bronze, silver, the GX checks and the sha256 and dHash of all 581,002 images ran on the full set ([gke-runbook.md](gke-runbook.md#what-session-7-changed)). The dedup was stopped by its no-progress watchdog after the blocking, which found 1,691,860 pairs within 3 bits: on the full set that threshold does not pick out near duplicates, and the stage that stalled is not known. The sample and gold depend on it. The duplicate counts in the data cards are those of the local images |
| Image statistics on the full set (GKE) | not planned | 3 executor cores need about 3.6 h for 581,002 images ([gke-runbook.md](gke-runbook.md#what-session-5-changed)); the statistics stay limited to the local images, and `has_image_stats` is false on the full set by design |
| Fitzpatrick17k and SCIN | backlog | outside the time box; their terms are recorded in [sources.md](sources.md) |
