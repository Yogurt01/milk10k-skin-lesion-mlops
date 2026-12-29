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
| Multi-source data (licence review, ISIC collection adapters, Derm7pt and PH2, shared taxonomy and dedup, per-source data cards, Fitzpatrick17k and SCIN) | planned next | time-boxed; this row is replaced by what was done and what was not |
