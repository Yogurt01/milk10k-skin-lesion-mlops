# Prediction drift view

The main project's API publishes one event per prediction when `PREDICTION_EVENTS` is on (off by default). A Flink job computes the predicted class distribution per window and its PSI against a reference. An exporter turns the latest window into Prometheus gauges, and a Grafana dashboard shows them. Design and decisions: [extensions-design.md §2](extensions-design.md#2-prediction-drift-view).

```
POST /predict ─(flag on)─► serving.prediction-events ─► Flink prediction-drift (HOP 5 min / 1 min)
   ─► serving.prediction-drift ─► drift exporter :9464 ─► Prometheus (job prediction-drift) ─► Grafana "MILK10k: prediction drift"
```

## Run it

Nothing else may run: the demo needs about 4.1 GiB. `MILK10K_DATA_DIR` is the prepared MILK10k dataset that the main project's full parity test uses.

```bash
make -C dataplatform api-events-image     # the API image from serving/ at HEAD, plus confluent-kafka
make -C dataplatform drift-api            # main project: api (events on), prometheus, grafana
make -C dataplatform drift-up             # Kafka, the Flink session cluster, the drift exporter
make -C dataplatform drift-submit         # the Flink job prediction-drift
MILK10K_DATA_DIR=<prepared dataset> make -C dataplatform drift-load   # 10 min MILK10k, then 10 min HAM10000
make -C dataplatform drift-down           # stops both projects' demo services (volumes are kept)
```

Grafana: <http://127.0.0.1:3000>, dashboard **MILK10k: prediction drift**. `PHASE_MINUTES=5` shortens the load. `DRIFT_JOB_ARGS=--from-earliest` replays the event topic from the start (the replay variant of design §2.7).

## Parts

| Part | Where | What it does |
|---|---|---|
| Publisher | `serving/src/milk10k_serving/events.py` (main project) | with the flag on, `produce()` to a local librdkafka queue after the response is built. A full queue, an error or a failed delivery is counted in `milk10k_prediction_events_dropped_total{reason}`, never raised |
| API image with events | `events/api.Dockerfile` | the main project's image at the same commit plus `confluent-kafka==2.16.2` from hashed requirements: 659 MB, against 637 MB for the base |
| Topics | `kafka/init.sh` | `serving.prediction-events` and `serving.prediction-drift`, 1 partition each, 7 days |
| Flink job | `flink/jobs/prediction_drift.py` | pure SQL, no Python UDF: `HOP(event_ts, 1 min, 5 min)`, watermark 30 s, 11 counts and shares, mean P(malignant), smoothed PSI (0.5 per class), NULL below 100 events |
| Reference | `reference/prediction_reference.csv`, `tools/prediction_reference.py` | the released model's predicted class shares on the 5,240 training lesions (argmax of the mean of the three seeds' out-of-fold files), with their sha256 |
| Exporter | `events/exporter.py`, in the Feast image | the latest window as gauges; an older or duplicated window never replaces a newer one; nothing is exported before the first window, and no PSI sample when the window's PSI is NULL (the panel shows a gap). The first version used plain gauges, which export 0 from start-up; the second run's screenshot still shows that short 0 before the first window |
| Scrape job | `monitoring/prometheus/prometheus.yml` (main project) | `prediction-drift`, DNS discovery of `drift-exporter:9464`. Without the demo, the name does not resolve and the job has no target |
| Dashboard | `monitoring/grafana/dashboards/prediction-drift.json` (main project) | class share per window (stacked), the latest window against the reference, PSI with a warning line at 0.5, events per window, mean P(malignant), age of the last window, events sent and dropped |
| Two projects | `compose/serving-events.yaml`, `compose/api-events.override.yaml` | Kafka and the exporter join the main project's internal network `milk10k_monitoring`. The API runs the image with events, with tracing off. The main project's `compose.yaml` is not edited |
| Load generator | `events/loadgen.py` | 1 request per second, at most 2 in flight, in two phases (below) |

## The load

| Phase | Images | Metadata |
|---|---|---|
| `reference-like` (10 min) | the 479 MILK10k test lesions of the main project, the dermoscopic and the clinical image | their real age, sex, site and skin type |
| `shifted` (10 min) | HAM10000: 9,968 of the 10,015 sample images, dermoscopic only | sex and age from the package metadata; site sent as missing; `fitzpatrick_type=3` |

Each phase takes its images in a fixed shuffled order (seed 7). In 10 minutes the first phase sends 601 requests, so 122 lesions are sent twice. No image is chosen by its prediction. The 47 HAM10000 images without a sex value are left out, because the API requires sex.

The `fitzpatrick_type=3` in the HAM10000 phase is a placeholder, not data: HAM10000 has no skin type and the API requires one. It is part of the input shift the dashboard shows.

## Results

One run of both phases, 1,202 requests, all 200. The API counted 0 dropped events.

PSI per window, from the output topic. Each window is 5 minutes and one ends every minute:

| Windows | Events per window | PSI | Largest predicted classes |
|---|---:|---:|---|
| MILK10k only: 5 full windows, plus 1 with 7 s of HAM10000 at its end | 300-301 | 0.184-0.296 | BCC 0.31-0.35, SCCKA 0.18-0.21, NV or BKL 0.12-0.14 |
| the first minutes of the load (3 windows) | 127, 187, 247 | 0.226, 0.181, 0.167 | BCC 0.34-0.36, SCCKA 0.17-0.18 |
| switching to HAM10000 (4 windows) | 301 | 0.249, 0.422, 0.745, 1.233 | NV rises from 0.25 to 0.56 |
| HAM10000 only (5 windows) | 300 | 2.188-2.271 | NV 0.64-0.66, MEL 0.08-0.11 |
| the first 2 windows (under 100 events) | 7, 67 | none (NULL) | |

The last window, which ends after the load stopped, does not close until the next event moves the watermark.

Whole phase, counted by the load generator with the same smoothed measure:

| Phase | Predictions | PSI | Shares (largest) |
|---|---:|---:|---|
| MILK10k test lesions | 601 | 0.230 | BCC 0.33, SCCKA 0.19, NV 0.12, AKIEC 0.12, BKL 0.11 |
| HAM10000 | 601 | 2.336 | NV 0.67, MEL 0.08, BKL 0.08, BCC 0.07, BEN_OTH 0.07 |
| Reference (training, out of fold) | 5,240 | 0 | BCC 0.49, NV 0.18, SCCKA 0.09, MEL 0.06, BKL 0.06, AKIEC 0.06 |

**Warning threshold.** The PSI panel has one warning line at 0.5. It comes from the measured baseline, not from the usual 0.1 / 0.25 rule: the MILK10k phase measured 0.23 (windows up to 0.30) because the reference is the out-of-fold mix on the training lesions and the test set's predicted mix differs from it. 0.5 sits above that baseline and far below the 2.2 of HAM10000. It is a line on the dashboard, not an alert rule.

**What this shows.** Switching from MILK10k to HAM10000 images raises PSI from about 0.2 to about 2.2. That is a real domain shift on real images: other clinics, dermoscopic images only, a different class mix, and the skin-type placeholder. It is not a model failure, and the images were not chosen by their predictions.

The MILK10k phase does not sit below 0.1. Its predicted mix has less BCC and more SCCKA and AKIEC than the training reference. The main project's stored predictions for the same 479 test lesions (`training/results/predictions/final-P1a-kg.csv`) give PSI 0.239 against the reference. So this is the test set's own predicted mix, not a fault in the pipeline. With about 300 events, a window drawn from the reference itself would score about 0.03 (the small-sample bias in design §2.4), so the 0.2 is a moderate difference between the test set and the training predictions, and the 2.2 is a large one.

**Flag off.** The main project with its default settings was compared before and after the change, in process, on the 6 sample lesions. The `/predict` bodies, the status codes, the header names and the 27 `/metrics` series were identical. `make test-all` with the 479-lesion parity test passed (counts in the main project's checks below).

**A Kafka that cannot be reached** (in the API image with events, no network): the publisher was created in 61 ms; 100 `publish()` calls took 0.9 ms in all; shutdown waited 2.0 s (the flush limit). Events still queued at shutdown are lost and are not counted as dropped.

**Memory** (`docker stats` every 3 s, 264 samples, the default variant: TaskManager with 4 slots and 1,536 MB). All containers together peaked at 4,094 MiB in one sample. Peaks per service:

| Service | Peak |
|---|---:|
| API (events on) | 2,099 MiB |
| Flink TaskManager | 682 MiB |
| Kafka | 554 MiB |
| Grafana | 470 MiB |
| Flink JobManager | 418 MiB |
| Prometheus | 68 MiB |
| Drift exporter | 25 MiB |

Swap grew by 147 MiB, so neither the lighter variant nor the replay variant was needed.

## Not done yet

- The dashboard was checked through Prometheus and Grafana's store: Prometheus held 11 share series and a top PSI of 2.27, and Grafana's store held `milk10k-prediction-drift`. It was not checked by eye; the screenshot will show it.
- No alert rule on PSI. The main project's alert rules are unchanged.
- The Flink image still carries the jobs from its last build. Compose mounts `flink/jobs/` over them, so the demo ran the committed job.
