# Diagrams

Each diagram is a Mermaid source (`<name>.mmd`) with the SVG rendered from it (`<name>.svg`). The docs embed the SVG.

| Diagram | Shows | Used in |
|---|---|---|
| `overview` | the services of the local stack in layers (sources, ingest and processing, storage, serving) and how they connect to the main project | [README](../../README.md) |
| `batch-path` | the tasks of the `lake_batch` DAG in order, with the GX gate's exits | [orchestration.md](../orchestration.md) |
| `multi-source-path` | the tasks of the `multi_source` DAG in order, with the taxonomy and GX gates and the export run by hand | [multi-source.md](../multi-source.md) |
| `stream-path` | a clinic change from the writer to the online and the offline store, with the late and refused paths | [stream.md](../stream.md) |
| `gke-deployment` | the two Terraform roots, the cluster's namespaces and the buckets of the full set | [gke-design.md](../gke-design.md), [README](../../README.md) |

After changing a source, render all of them with the pinned Mermaid CLI image (no network):

```bash
make -C dataplatform diagrams
```

Colours follow one zone per stack: blue for the local Compose stack, teal for Kubernetes, green for Google Cloud, orange for observability, purple for CI, grey for anything outside. Solid lines are the normal path. Dashed lines mean one thing per diagram, named in its key at the bottom: an optional extension in `overview`, the schema registry in `stream-path`; a step run by hand in `multi-source-path`; `batch-path` and `gke-deployment` have none. Labels are SVG text, so a browser shows them in its own sans-serif font when Nunito is not installed.
