# Extensions design: prediction drift view, training-set lineage, image scan

Three additions that connect the data platform to the model service of the main project. Each is time-boxed and dropped first if time runs short. All three are built; how to run them and the measured results are in [drift-view.md](drift-view.md), [training-set-lineage.md](training-set-lineage.md) and [image-scan.md](image-scan.md). This note keeps the design as it was agreed, with short notes where the build differs.

| Item | In one line |
|---|---|
| **Prediction drift view** | the API publishes one event per prediction (flag, off by default) → Kafka → a Flink job computes the class distribution per window and its drift from a reference → an exporter feeds Prometheus → a new Grafana dashboard |
| **Training-set lineage** | build a training set from `gold.image_labels` + Feast historical retrieval and log, in a new MLflow experiment, the Iceberg snapshot of every input, the feature view definitions and a content hash; a re-run reproduces the hash |
| **Image scan** | a Jenkins stage in the data platform's job scans the pinned MinIO image and the platform's own images with Trivy and archives the reports |

Backlog only (§6): OpenLineage + Marquez, and Spark batch inference with the ONNX model.

## 1. Versions

Checked when this note was written (release feeds, Docker Hub, the committed locks). Nothing is installed yet.

| Component | Version | Where it is pinned or comes from | Source |
|---|---|---|---|
| Kafka client in the API (prediction events) | `confluent-kafka` **2.16.2** | the version already in `dataplatform/uv.lock` (Feast group); installed only in the events image of the API, with its hash | <https://pypi.org/project/confluent-kafka/2.16.2/> |
| Kafka broker | 4.4.0, the digest already pinned | `dataplatform/compose/compose.yaml` | versions.md, Stream stage |
| Flink and PyFlink | 2.3.1, the Flink job image | `flink/uv.lock`; the `json` format ships with Flink | versions.md, Stream stage |
| Drift exporter | `prometheus-client` 0.24.1 and `confluent-kafka` 2.16.2, both already in `dataplatform/uv.lock`; runs in the Feast image | no new package | `uv.lock` |
| Prometheus, Grafana | v3.16.0 and 13.3.1 (the main project's pinned digests) | the main project's `compose.yaml`; nothing changes | |
| MLflow | **3.18.0**, the store and the venv of the main project (`artifacts/mlflow/mlflow.db`, SQLite) | `scripts/requirements-mlflow.txt` of the main project; used, not changed | <https://pypi.org/project/mlflow/3.18.0/> |
| Feast | 0.69.0 (the Feast image) | `uv.lock` | versions.md, Feature store stage |
| Trivy | **0.77.0** (released 2026-12-01), image `aquasec/trivy@sha256:6c905f47039ccead7e05e9c452b9a880e02d5a410d7eb6b70fa71fd9f7f54a36` | pinned by digest in the stage | <https://github.com/aquasecurity/trivy/releases/tag/v0.77.0>, <https://hub.docker.com/r/aquasec/trivy/tags> |

**Trivy supply-chain incident.** Advisory GHSA-69fq-xp46-6x23 (critical, published 2026-03-21) describes malicious releases published with stolen credentials:

- Trivy v0.69.4 binaries and images, and the `latest` tag during the window (about 3 hours on 2026-03-19);
- Docker Hub images v0.69.5 and v0.69.6 (about 10 hours on 2026-03-22);
- 76 of 77 tags of `trivy-action` and all tags of `setup-trivy`.

Versions up to v0.69.3, and the releases after the incident, are not affected (<https://github.com/aquasecurity/trivy/security/advisories/GHSA-69fq-xp46-6x23>).

Consequences here:

- The image is pinned **by digest**, never by `latest` or a tag alone.
- Neither GitHub action is used.
- The build checks the image's cosign signature once before the digest is pinned [verify the signing identity in the build].

## 2. Prediction drift view

### 2.1 Flow

```
POST /predict ──(after the response is built, flag on)──► librdkafka queue ──► topic serving.prediction-events
                                                                                    │
                       Flink SQL job prediction-drift: hop window 5 min, slide 1 min, event time
                                                                                    ▼
                                                              topic serving.prediction-drift (one row per window)
                                                                                    │
                                    drift exporter (Python, prometheus_client) keeps the latest window as gauges
                                                                                    ▼
                                    Prometheus (one added scrape job) ──► Grafana dashboard "Prediction drift"
```

### 2.2 The publisher in the API

**Settings** (environment variables; all optional, as for the existing settings):

| Variable | Default | Meaning |
|---|---|---|
| `PREDICTION_EVENTS` | `false` | turns the publisher on |
| `PREDICTION_EVENTS_BOOTSTRAP` | empty | Kafka bootstrap servers; must be set when the flag is on (startup fails with a clear message otherwise, as for any invalid setting) |
| `PREDICTION_EVENTS_TOPIC` | `serving.prediction-events` | topic name |

**Flag off is the current behaviour, exactly.** With the flag off, `create_app` creates no publisher (`app.state.events = None`). It imports nothing new: the Kafka client is imported inside the publisher module's constructor, which only runs with the flag on. It registers no new metric. `/predict` gains one line, `if events is not None: events.publish(...)`, after the existing `p_malignant` observation, and that line does nothing when the publisher is `None`. The lifespan gains a matching `if` for the flush on shutdown. So with the flag off:

- the response bodies are unchanged;
- the status codes and headers are unchanged;
- `/metrics` exposes the same series;
- the traces are unchanged.

The parity tests (`tests/test_predictor_parity.py`, `tests/test_http_parity.py`) run with the default settings, so they run the flag-off path. The main project's image is unchanged as well: `serving/requirements.txt` and `serving/Dockerfile` are not touched, so the image gains only the new module file and the changed lines.

**Flag on: the request never waits for Kafka and never fails because of it.**

- **Producer:** created at startup. librdkafka connects in its own threads, so the constructor does not block.
- **Settings:**
  - `queue.buffering.max.messages=10000`, `linger.ms=200`;
  - `message.timeout.ms=30000`;
  - `acks=1`, `enable.idempotence=false`: an event is telemetry; a rare duplicate or loss is acceptable and is counted.
- **`publish()`:** serialises a small JSON object and calls `produce()`. That call only appends to the local queue, which takes microseconds, and the call runs in the event loop after the prediction. It is wrapped in `try/except`: a `BufferError` (queue full, for example because Kafka has been down for a while) or any other exception increments `milk10k_prediction_events_dropped_total{reason}` and is logged at most once a minute. The response is returned whatever happens.
- **Delivery:** a daemon thread calls `poll(0.5)` in a loop to run the delivery callbacks. Failed deliveries count as `reason="delivery"`.
- **Kafka down:** events wait in the queue up to `message.timeout.ms` (30 s), then count as dropped. When the queue is full, new events are dropped at once. Memory is bounded by the queue size: about 10,000 × 600 bytes ≈ 6 MB.
- **Shutdown:** the lifespan calls `flush(2)`, so stopping the API waits at most 2 s more.
- **Metrics with the flag on only:** `milk10k_prediction_events_sent_total` and `milk10k_prediction_events_dropped_total{reason}`.

### 2.3 Event schema

JSON, UTF-8, one object per message:

| Field | Type | Example |
|---|---|---|
| `schema_version` | int | `1` |
| `event_id` | string (UUID4) | random per event; no link to the request or the client |
| `event_time` | string, ISO 8601 UTC, milliseconds | when the response was ready |
| `model`, `model_version` | string | from the model package (as in the response) |
| `diagnosis` | string | the predicted class, one of the 11 |
| `p_malignant` | double | |
| `probabilities` | object, 11 doubles | |
| `clinical_image_used` | boolean | |
| `metadata_missing` | array of field names | e.g. `["age_approx"]`, names only |

Not in the event:

- image bytes or hashes;
- the metadata values (age, sex, site, skin type);
- client address, headers, request or trace ids, file names.

This matches the rule the API already follows for metric labels.

**JSON, not Avro through Apicurio.** The API would need a schema-registry client and the registry on its startup path, which is more code in the main project for one producer. The Flink job reads JSON with the built-in format and a declared schema, and `schema_version` lets a later version change the shape.

**Topic** `serving.prediction-events`:

- 1 partition. One API produces about 1-3 events per second; a single partition keeps the event-time watermark simple, since no idle partitions hold it back.
- Key `model_version`.
- `retention.ms` 7 days, `cleanup.policy=delete`.
- Created by the existing `kafka-init` service with the other topics.

### 2.4 The Flink job

**Job and windows:**

- A PyFlink Table API job, `flink/jobs/prediction_drift.py`, in the existing Flink image and session cluster, submitted like the other two jobs.
- Watermark: `event_time - INTERVAL '30' SECOND`.
- Window: `HOP(event_time, INTERVAL '1' MINUTE, INTERVAL '5' MINUTE)`. That gives one result row per minute, each over the last 5 minutes.

**Why 5-minute windows.** The drift measure is biased upwards on small samples. For k classes and n events in a window, PSI between a sample and its own source is roughly (k − 1)/n [approximation, to be measured with the reference-like load]: about 0.17 for 60 events, 0.03 for 300. At the API's sustainable rate of about 1 event/s, 5 minutes give about 300 events.

**Output per window:**

- `window_start`, `window_end`, `events`;
- 11 counts and 11 shares, one per class;
- `mean_p_malignant`;
- `psi`.

**The reference distribution:**

- **Source:** the class shares the released model predicts on held-out training data, the argmax of the mean of the three seeds' out-of-fold files (`training/results/oof/P1a-kg-s4{2,3,4}_oof.csv`, 5,240 lesions).
- **Shares:**

  | BCC | NV | SCCKA | MEL | BKL | AKIEC | DF | INF | VASC | BEN_OTH | MAL_OTH |
  |---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
  | 0.4922 | 0.1752 | 0.0924 | 0.0647 | 0.0615 | 0.0609 | 0.0176 | 0.0149 | 0.0120 | 0.0076 | 0.0011 |

- **File:** `dataplatform/reference/prediction_reference.csv`, holding the counts, the source files and their sha256.
- **Why predictions, not labels:** prediction-to-prediction compares like with like. Comparing predictions with the training labels would show drift even on training data, because the model is not perfect.

**The drift measure: PSI.** PSI = Σᵢ (pᵢ − qᵢ) · ln(pᵢ / qᵢ) over the 11 classes, where p is the window share and q the reference share. Both get additive smoothing (0.5 per class before normalising), so an empty class gives a finite value.

**Why PSI:**

- KL(p‖q) is asymmetric and becomes infinite when a window has a class the reference almost never predicts (MAL_OTH: 0.11 %).
- Jensen-Shannon is bounded and symmetric, but it has no common alert thresholds.
- PSI is symmetric (it is the sum of both KL directions) and its usual bands (< 0.1 stable, 0.1-0.25 moderate, > 0.25 large) are widely used in monitoring.
- It is plain SQL arithmetic (`LN`), so no Python UDF and no Beam worker is needed.

A window with fewer than 100 events gets `psi = NULL`, so the dashboard shows a gap rather than a noisy number.

**Output topic** `serving.prediction-drift`: 1 partition, 7 days, JSON. No Iceberg table: the dashboard is the consumer, and the events can be replayed from the source topic.

### 2.5 From the windows to Prometheus

| Way | How | For | Against |
|---|---|---|---|
| Flink's Prometheus metric reporter | the job registers gauges per class in a Python UDF; Prometheus scrapes the TaskManager | no other process | needs a Python UDF (Beam worker memory) for values that are plain SQL; metric names carry Flink's scope (job, task, operator ids) and change when the job is resubmitted; the TaskManager must expose a port and be scraped |
| Pushgateway | the job or a consumer pushes | | still needs a scrape job; stale values stay until deleted |
| **Exporter reading the output topic** | a small Python process consumes `serving.prediction-drift` (consumer group `drift-exporter`, from the latest offset at start, then each new window) and serves the latest window as gauges on port 9464 | stable metric names; the Flink job stays pure SQL; restartable; about 50 MB | one more small process |

**Chosen: the exporter.** It runs in the Feast image, which already contains both packages, so no new image is built. Its metrics:

- `prediction_window_share{class}` and `prediction_reference_share{class}`;
- `prediction_window_events`, `prediction_window_psi`, `prediction_window_mean_p_malignant`;
- `prediction_window_end_timestamp_seconds`, for a "last window" age panel.

**The scrape job.** Prometheus only scrapes the targets in its file, so `monitoring/prometheus/prometheus.yml` needs one more job. This is a change outside the first agreed touch points (§5); it is approved. The job uses DNS discovery, as the existing `api` job does:

```yaml
  - job_name: prediction-drift
    dns_sd_configs:
      - names: [drift-exporter]
        type: A
        port: 9464
        refresh_interval: 15s
```

When the exporter is not running, the name does not resolve and the job has **no target**. So no `up` series exists, no alert rule sees it (the rules only use `job="api"`), and the main project's monitoring behaves exactly as today.

### 2.6 Grafana dashboard

One new provisioned file, `monitoring/grafana/dashboards/prediction-drift.json` (uid `milk10k-prediction-drift`), using the provisioned datasource uid `prometheus`. The existing file provider picks it up; no provisioning file changes.

| Panel | Query |
|---|---|
| Predicted class share per window, with the reference as dashed lines | `prediction_window_share`, `prediction_reference_share` (time series, 11 series) |
| PSI against the reference, with bands at 0.1 and 0.25 (built: one warning line at 0.5, from the measured baseline; see [drift-view.md](drift-view.md#results)) | `prediction_window_psi` |
| Events per window | `prediction_window_events` |
| Mean P(malignant) per window | `prediction_window_mean_p_malignant` |
| Age of the last window | `time() - prediction_window_end_timestamp_seconds` |
| Events sent and dropped by the API | `rate(milk10k_prediction_events_sent_total[5m])`, `rate(milk10k_prediction_events_dropped_total[5m])` by `reason` |
| Reference distribution | a bar gauge of `prediction_reference_share` |

### 2.7 Two Compose projects on one laptop

**Network.** The main project's services share its internal network `milk10k_monitoring`. A new data platform Compose file, `dataplatform/compose/serving-events.yaml`, used only by the demo targets, attaches two services to that network as an **external** network:

- `kafka`, with the network alias `kafka`. Its internal listener `kafka:19092` then resolves from both projects, so no new listener is needed. (Built: the API's bootstrap is `kafka:19092`; this note first named `kafka:9092`, which is the host-facing listener.)
- `drift-exporter`, with the alias `drift-exporter`, so Prometheus finds it.

The main project's `compose.yaml` is not edited.

**The API with the flag on.** The demo target starts the main project's `api` service with a second Compose file from the data platform, `dataplatform/compose/api-events.override.yaml`, passed with `-f` after the main project's file. The override:

- sets the image to `milk10k-api-events:<tag>`. That image is built `FROM` the main project's API image and only adds `confluent-kafka==2.16.2` with its hash (`dataplatform/events/api.Dockerfile`).
- sets `PREDICTION_EVENTS=true` and `PREDICTION_EVENTS_BOOTSTRAP=kafka:9092`.

Without the override, `make up` in the main project starts the unchanged image with the flag off.

**Memory.** Budget about 5-6 GiB available.

| Service | Measured | Source |
|---|---:|---|
| API (15-member ONNX ensemble, 2 parallel requests) | 2,084 MiB peak (cgroup) | main project, memory-limit test |
| Prometheus, Grafana | about 0.3-0.4 GiB together [verify] | to measure |
| Kafka | 552 MiB peak | freshen demo |
| Flink JobManager + TaskManager | 352 + 689 MiB peak | freshen demo |
| Drift exporter | about 50-100 MiB [estimate; the Feast consumer without a JVM peaked at 201 MiB] | to measure |
| Load generator | about 50 MiB | to measure |
| **Total** | **about 4.1-4.3 GiB** | |

What is **not** started: Jaeger (`API_OTLP_ENDPOINT=` turns tracing off), node-exporter, cadvisor, clinic-db, Debezium Connect, Apicurio, the writer, MinIO, Trino, Airflow. The drift path needs none of them: JSON events, no CDC.

**Measure plan.**

- Sample `docker stats` every 3 s for the whole demo, as in the earlier stages.
- Stop at once if swap use passes 1 GiB.
- Report the maximum per service and the total.

**The lighter variant, if the total is above the budget:**

1. The TaskManager with 1 slot and a 512 MB process size.
2. The API with `MAX_CONCURRENT_PREDICTIONS=1` (fewer working buffers), at 1 event/s.

If that is still too much, the Flink job is replaced by a **replay variant**:

- The API publishes for a few minutes while Flink is off.
- The API stops.
- Flink and the exporter start and process the topic from the earliest offset.

The windows then come from event time, so the dashboard shows the same result, and the API and Flink never run at the same time.

### 2.8 Load generator

`dataplatform/events/loadgen.py` sends `POST /predict` requests at a fixed rate (default 1 request/s, at most 2 in flight, matching the API's two prediction slots). It runs two phases, 10 minutes each:

| Phase | Images | Metadata | Source |
|---|---|---|---|
| `reference-like` | MILK10k: the 479 lesions of the main project's test set | their real metadata (age, sex, site, skin type) from `test_metadata.csv` | `MILK10K_DATA_DIR`, the prepared dataset the full parity test uses |
| `shifted` | HAM10000: the images of the sample package | sex and age from the package metadata; site sent as missing; `fitzpatrick_type=3` | `DP_DATA_DIR`, the same files as the lake |

- **No selection by prediction.** Images are taken in a fixed shuffled order (seed 7), never chosen by what the model predicts for them. Selecting by prediction would make the drift view show the selection.
- **What the PSI rise means.** The reference is the model's predicted class mix on MILK10k training data (§2.4). The first phase sends other MILK10k lesions, so its PSI should stay low. (Measured: about 0.2, not below 0.1, because the test set's predicted mix differs from the training one; the stored test predictions give 0.239. See [drift-view.md](drift-view.md#results).) The second phase sends HAM10000 images, a different dataset (other clinics, dermoscopic images only, a different class mix), so its PSI should rise. The dashboard shows a real domain shift, MILK10k → HAM10000, on real images; it is not a model failure, and it is not staged.
- **The skin-type placeholder.** The API requires a skin-type code. HAM10000 has none, so only the `shifted` phase sends a fixed `fitzpatrick_type=3`. That is a stated placeholder, not data, and it is part of the shift the dashboard shows. The `reference-like` phase sends the real values.
- **Licence.** Both datasets are CC BY-NC 4.0 (MILK10k: MILK study team; HAM10000: per image), non-commercial use. No image leaves the laptop.

### 2.9 Tests and evidence

**Tests in the main project** (new file `tests/test_prediction_events.py`; the main project's CI runs it):

- Flag off: `create_app` makes no producer, `/metrics` has no `prediction_events` series, and a `/predict` response is identical to the one from a build without the module (same fake predictor).
- Flag on with a fake producer:
  - the event has exactly the §2.3 fields and no metadata values;
  - a `BufferError` from `produce()` gives a 200 response and `dropped{reason="queue_full"}` 1;
  - `produce()` raising any exception still gives a 200;
  - a bootstrap that cannot be reached does not delay startup.
- Settings:
  - the three variables are parsed;
  - the flag on with an empty bootstrap fails at startup;
  - `.env.example` lists them (the existing test).

**Tests in the data platform:**

- the PSI SQL against a NumPy reference on fixed counts;
- the window job on a fixed event file (the replay-test pattern of the stream stage);
- the exporter's gauge update from a sample row;
- the reference file's sha256 against the OOF files.

**Evidence:**

- the main project's `make test` and the parity tests passing with the change;
- a measured flag-off comparison: the `/predict` response and `/metrics` series names before and after the change;
- the Grafana dashboard during the two-phase demo (MILK10k, then HAM10000);
- `docker stats` peaks.

Screenshot: the dashboard with both halves of the demo.

### 2.10 Risks

| Risk | Fallback |
|---|---|
| Both stacks exceed the memory budget | the lighter variant, then the replay variant (§2.7) |
| A change in the main project breaks its CI | all changes behind the flag; the parity tests run first; the change goes in on its own commit, so it can be reverted alone |
| The scrape-job change is not approved | the exporter also writes the latest window to a JSON file; the dashboard would then need a JSON datasource plugin, which is a provisioning change too. If neither is approved, the drift view stays in the Flink UI and the output topic, and the Grafana part is recorded as not done |
| Watermark stops when the load stops | expected: the last window closes with the next event; the "age of the last window" panel shows it |

## 3. Training-set lineage in MLflow

### 3.1 The training set

**Inputs:**

- `lake.gold.image_labels`: one row per image with `isic_id`, `event_timestamp` and the labels `diagnosis_1` and `is_malignant`.
- The Feast feature view `image_features` (25 features).

**Build:** `feature_repo/jobs/training_set.py` reads the labels at the table's current snapshot and calls `get_historical_features` with that table as the entity frame. This is the same retrieval as the label check of the point-in-time tests.

**Output:**

- **Data:** a Parquet file under `DP_REPORTS_DIR/training_sets/<hash>.parquet`, outside git.
- **Lineage:** a JSON manifest next to it.

### 3.2 What is logged

| What | How |
|---|---|
| Iceberg snapshot of every input | `gold.image_labels` and `gold.image_features` (the feature view's source table): `snapshot_id`, `committed_at`, `operation`, row count, read from the `snapshots` metadata tables; tags `iceberg.<table>.snapshot_id`, params for the counts |
| Feature views | names, feature names in order, entity, TTL, and the sha256 of each view's serialised definition (`FeatureView.to_proto().SerializeToString(deterministic=True)`); the Feast project, Feast version and the registry's `last_updated` |
| Retrieval settings | the entity frame's timestamp column, the `full_feature_names` setting |
| Dataset | an MLflow dataset entity (`mlflow.log_input`) named `milk10k-training-set`, with the content hash as its digest, the row count and the schema; the manifest's sha256 as a tag |
| Code | git commit of the repository and whether the tree was clean |

**Store and isolation:**

- **Store:** the main project's SQLite store, `artifacts/mlflow/mlflow.db`.
- **Experiment:** a new experiment, `milk10k-training-set-lineage`. The existing experiment, `milk10k-run-history`, is never opened for writing.
- **What is written:** tags, params, metrics and a dataset entity, all rows in the tracking database. Nothing goes to the artifact store, so the main project's artifact root setup is not involved.
- **How:** a host-side step runs `dataplatform/lineage/log_to_mlflow.py` with the main project's MLflow venv (`make mlflow-import` creates it; mlflow 3.18.0). The data platform's own lock does not gain MLflow.
- **Proof:** before logging, the step copies the store file. After logging, it checks that the main experiment's run count and a hash of its runs' rows are unchanged, and it restores the copy if not.

### 3.3 The content hash

One sha256 over a canonical serialisation, defined so that the same rows give the same hash on any machine and in any Spark partitioning:

1. **Header:** the format version `ts-hash-v1`, then the column names and their types in output order: the labels, then the features in the view's declared order, prefixed `image_features__`.
2. **Rows:** sorted by `isic_id`, then `event_timestamp`.
3. **Values:**
   - doubles as `float.hex()` (exact, no rounding);
   - integers in decimal;
   - booleans as `0`/`1`;
   - strings as UTF-8;
   - timestamps as microseconds since the epoch in UTC;
   - null as `\N`.
4. **Separators:** fields with `\x1f`, rows with `\x1e`, streamed into the hash without holding the whole set as one string.

**What changes the hash:** any changed label or feature value, an added or removed row, a changed column set, order or type, or a different feature view definition (through the column list).

**What does not change it:** a new snapshot whose data is the same (for example a re-run of gold that writes no new versions), the Spark partitioning, the run time. So the hash identifies the content, and the snapshot ids identify where it came from.

### 3.4 Re-run test

- **Unchanged input:** `make -C dataplatform training-set` twice, then `training-set-verify`. Both runs log the same hash, and the second records that the snapshot ids are equal.
- **Changed input:** the test appends one new version of one image's features in a test namespace, using the same fixture approach as the point-in-time tests, and builds the set again. The hash differs and the manifest names the table whose snapshot changed. The fixture is then dropped.
- **Pinned re-run:** when the current snapshots differ from the logged ones, `training-set --as-of <run id>` reads the logged snapshots through Iceberg time travel (`VERSION AS OF`) and reproduces the old hash. The labels can be read at a snapshot directly. For the features, the retrieval uses a temporary Feast `SparkSource` with a `query` that reads the logged snapshot, in a throw-away project, as in the point-in-time tests [verify in the build that Feast's Spark source accepts a time-travel query].

**Evidence:**

- the MLflow UI showing both runs with the same digest, and the run with the changed input showing a different one;
- the test output.

Screenshot: the MLflow run page with the snapshot tags and the dataset.

**Risks:**

| Risk | Fallback |
|---|---|
| The pinned re-run's time-travel query is rejected by Feast's Spark source | the pinned re-run checks the labels and features with the plain Spark as-of query of the point-in-time lake test, and reports a mismatch |
| The main project's store is changed by accident | the copy and the before/after check in §3.2 |

## 4. Image scan with Trivy in Jenkins

### 4.1 The stage

A new stage, `Image scan`, at the end of `dataplatform/ci/Jenkinsfile`. It runs `make -C dataplatform scan-images`, so the same scan also runs by hand.

**Image list.** It comes from the Makefile's image variables (`SPARK_IMAGE`, `FLINK_IMAGE`, `FEAST_IMAGE`, `AIRFLOW_IMAGE`, and the MinIO digest from `compose.yaml`). The image-slimming work changes tags in one place, the Makefile, and the scan follows. An image tag that does not exist on the Docker host is reported as "not built" and makes the build **UNSTABLE**, not failed: CI does not build the 3.5 GB job images.

**How Trivy runs.** The Jenkins container uses the host Docker daemon through its socket, so Trivy runs as a sibling container:

```
docker run --rm --memory 1g -v trivy-cache:/root/.cache/trivy -v /var/run/docker.sock:/var/run/docker.sock:ro \
  aquasec/trivy@sha256:6c905f47… image --image-src docker --scanners vuln --severity HIGH,CRITICAL \
  --format json --output /reports/<name>.json <image>
```

- **Image source:** the local images are read from the daemon (`--image-src docker`). The MinIO image is pulled by digest from `cgr.dev` (`--image-src remote`); nothing is mirrored.
- **Memory:** Trivy has its own 1 GiB limit and does not count against the Jenkins container's 2 GiB. The images are scanned one after another.
- **Vulnerability database cache:** a named volume, `trivy-cache`, holds the vulnerability database and the Java database. The Spark and Feast images contain jars, which need the Java database. Trivy downloads them on the first run and refreshes them once a day; `--skip-db-update` is used when the cached database is younger than 24 hours. Size of the databases: [verify on the first run].
- **Time:** a 2-4 GB image takes about 1-3 minutes [estimate, measured on the first run]. The stage gets 20 minutes, and the job's timeout rises from 30 to 45 minutes.

### 4.2 Severity policy

**First build: report only** (`--exit-code 0`), so the baseline is known.

**From then on:** the stage fails on a CRITICAL vulnerability **that has a fixed version** (`--ignore-unfixed --exit-code 1 --severity CRITICAL`). HIGH findings are reported.

**Accepted findings:** `dataplatform/ci/trivyignore.yaml` lists each one with:

- the CVE id;
- the image;
- the reason (for example: the vulnerable code path is not used, or the base image has no fixed release yet);
- an expiry date (at most 90 days).

An expired entry fails the stage.

*As built:* the policy splits by image. Images we build fail on a CRITICAL finding with a fix; third-party images we only pin (MinIO, Debezium Connect, Kafka, Apicurio Registry) stay report-only, with an ignore entry and a reason for each such finding. The enforcing mode is not enabled yet. Details: [image-scan.md, Policy](image-scan.md#policy).

**Reports:**

- one JSON file per image and a text table per image;
- a `summary.txt` with counts per image and severity, archived as build artifacts;
- the table printed in the console log.

### 4.3 Evidence and risks

**Evidence:**

- a Jenkins build with the stage green (or UNSTABLE, with the reason);
- the archived reports;
- the summary in the log.

Screenshot: the stage view and the summary.

| Risk | Fallback |
|---|---|
| The Spark or Feast base has unfixed CRITICAL findings | they are not fixable by us; report-only for those with an ignore entry and a reason; the slimming work reduces the package count |
| Database download fails (rate limits) | the cached database is used; if none exists, the stage is UNSTABLE with the reason |
| Disk for the scans (layer extraction) | images are scanned from the daemon, one at a time; the cache volume is the only persistent use |

## 5. Touch points with the main project

The data platform's agreed rules allow three touch points with the main project for these items:

- a prediction-event publisher in the API behind a flag, off by default, with the parity test passing with the flag off;
- one new provisioned Grafana dashboard file;
- a new MLflow experiment, with the main project's runs untouched.

Every file of the main project these items would change:

| File | Change | Why it is needed | Within the agreed touch points? |
|---|---|---|---|
| `serving/src/milk10k_serving/events.py` (new) | the publisher | the feature | yes (API flag) |
| `serving/src/milk10k_serving/settings.py` | three settings and their docstring lines | the flag and its options | yes (API flag) |
| `serving/src/milk10k_serving/api.py` | create the publisher when the flag is on; one `publish` call in `/predict`; flush in the lifespan | the feature | yes (API flag) |
| `serving/pyproject.toml` | an optional extra `events = ["confluent-kafka"]` | `tests/test_dependencies.py` requires every import under `serving/src` to be declared; the extra is not installed in the main image | **outside the first list: approved** |
| `.env.example` (repository root) | the three variables, empty | `tests/test_settings.py::test_env_example_lists_every_setting` requires every setting to be listed | **outside the first list: approved** |
| `tests/test_prediction_events.py` (new) | the tests of §2.9 | flag-off and flag-on behaviour must be tested where the main CI runs | **outside the first list: approved** |
| `monitoring/prometheus/prometheus.yml` | one scrape job with DNS discovery | Prometheus cannot see the exporter otherwise (§2.5) | **outside the first list: approved** |
| `monitoring/grafana/dashboards/prediction-drift.json` (new) | the dashboard | the feature | yes (Grafana file) |
| `artifacts/mlflow/mlflow.db` (data, gitignored) | a new experiment's rows | the lineage runs | yes (MLflow experiment) |
| `serving/README.md` | a short paragraph on the flag | documentation | **outside the first list: approved** |

Not changed:

- `serving/requirements.txt`, `serving/Dockerfile`;
- the main project's `compose.yaml`, alert rules and Grafana provisioning files;
- the Jenkinsfile and the Jenkins image;
- MLflow scripts;
- the main project's Makefile.

The scan changes only `dataplatform/ci/Jenkinsfile` and adds `dataplatform/ci/trivyignore.yaml`, both data platform files. The Jenkins rule allows new stages scoped to the data platform's folder.

## 6. Backlog (not designed)

| Item | What it would need |
|---|---|
| OpenLineage + Marquez | Marquez (API, web UI, its own PostgreSQL: about 1 GB more) as a Compose profile; the OpenLineage provider in the Airflow image and the OpenLineage Spark listener jar in the Spark image, configured through `spark-defaults.conf`; a lineage graph of one `lake_batch` run as the evidence |
| Spark batch inference / embeddings with the ONNX model | ONNX Runtime and the model package in a Spark image (or a pandas UDF image); the 15-member ensemble needs about 2 GB per executor; an embeddings table for the 10,015 sample images with the time measured; a cost estimate for the full set on GKE from that time |

## 7. Order, constraints and effort

| Item | When | Must not run at the same time as | Estimate (hours of hands-on work) |
|---|---|---|---|
| Image scan | any time; best right after the image slimming, so the first baseline is of the final images (the scan follows the Makefile tags either way) | the image builds (disk and CPU); a GKE session needs no local images, so scanning between sessions is fine | 1-1.5 |
| Training-set lineage | after the Feast image is slimmed (the job is baked into that image, so it is rebuilt once); before or after the GKE block | the image builds; any other stack (it needs the features profile, up to about 3 GB with Spark) | 1.5-2 |
| Prediction drift view | after the Flink image is slimmed; outside GKE sessions and with every other stack off (about 4.2 GiB) | everything else, including image builds and Jenkins | 3-4 |
| **Total** | | | **5.5-7.5** (re-estimated from 3-5: about 2-3 hours more, mostly the main-project change and its tests) |

The main-project change (§5) is approved. The build starts after the slimmed images are on the integration branch.

## 8. Decisions

1. **Main-project files.** Approved beyond the first list: the optional extra `events` in `serving/pyproject.toml`, the three empty `PREDICTION_EVENTS*` variables in `.env.example`, `tests/test_prediction_events.py`, one scrape job in `monitoring/prometheus/prometheus.yml`, and a short paragraph in `serving/README.md` (§5).
2. **Events.** JSON, not Avro through Apicurio (§2.3).
3. **Drift measure.** Reference = the model's out-of-fold predicted class shares; smoothed PSI; 5-minute windows sliding every minute; no value below 100 events (§2.4). The load generator sends MILK10k test lesions with their real metadata, then HAM10000 images; no image is selected by its prediction (§2.8).
4. **Skin-type placeholder.** `fitzpatrick_type=3` only in the HAM10000 phase, documented (§2.8).
5. **Image scan.** The first build is report-only; after that, a CRITICAL finding with a fix fails the stage; accepted findings go in a dated ignore file with reasons (§4.2).
6. **Lineage store.** The main project's MLflow store through its venv, with the copy-and-check guard (§3.2).
7. **Effort.** 5.5-7.5 hours of hands-on work for the three items (§7).
