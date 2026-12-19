# Monitoring: Prometheus, Grafana, Jaeger

> **Research model, not a medical device.** Its output is not a diagnosis and must not be used for clinical decisions.

The [Compose stack](compose-stack.md) runs five monitoring services next to the API. Prometheus scrapes the API's
`/metrics`, node-exporter (host) and cAdvisor (containers). Grafana shows one provisioned dashboard. Jaeger stores a
trace of every `/predict`. The configuration files are in [`monitoring/`](../monitoring/README.md). The same alert
rules and an API dashboard also run on Kubernetes ([kubernetes.md](kubernetes.md)).

## Prometheus

- **Targets:** 4: `api`, `node`, `cadvisor` and `prometheus` itself. The API is scraped every 15 s and found by DNS
  (`api:8000`), so a second replica in profile `lb` is scraped too.
- **API metrics** ([`metrics.py`](../serving/src/milk10k_serving/metrics.py)): requests by route template / method /
  status, a latency histogram, running and waiting predictions, 503-busy rejections, model ready / load time / info,
  stage durations and a P(malignant) histogram. Unmatched paths are counted as `unmatched`, so labels stay bounded.
- **Alert rules** ([`alert-rules.yml`](../monitoring/prometheus/alert-rules.yml)): `ApiDown` (also when the target
  is missing), `ApiModelNotReady`, `ApiHighErrorRate` and `ApiHighLatencyP95`. promtool unit tests in
  `alert-rules.test.yml` cover them. No Alertmanager: alerts are shown at `/alerts`.
- **Checked:** all 4 targets were up about 20 s after `docker compose up` started. A burst of 15 parallel requests,
  repeated 32 times, gave 160 × 503: `ApiHighErrorRate` went pending after about 30 s and firing after about 90 s,
  and cleared about 60 s after the burst.

## Grafana

The dashboard "MILK10k: machine resources and API" is provisioned from
[`monitoring/grafana/`](../monitoring/grafana/) with its datasource. It has three rows:

- host CPU, memory, disk and network;
- CPU, memory, disk and network of each container;
- the API: request rate, `/predict` latency, predictions running, 503 rejections, inference time, model ready.

Every panel query returns data through the Prometheus API. The admin password comes only from `.env`. Analytics and
update checks are off, and a 150 s capture of each service's outgoing connections found none to a public address
([serving_measurements.md §10](serving_measurements.md#10-monitoring-stack-metrics-dashboards-traces)).

## Jaeger

The API sends traces over OTLP/HTTP to `jaeger:4318` when `OTEL_EXPORTER_OTLP_ENDPOINT` is set
([`tracing.py`](../serving/src/milk10k_serving/tracing.py)). One `/predict` is one trace with 22 spans: the server
span, 6 stages and 15 ensemble members. Probes and `/metrics` are not traced. Jaeger keeps up to 10,000 traces in
memory ([`config.yaml`](../monitoring/jaeger/config.yaml)).

- **Overhead:** tracing on and off differed by at most 17 ms on p50, no more than the spread between runs, so no
  overhead was measurable.
- **Fail-soft:** with Jaeger stopped, 10 of 10 predictions returned 200; the API logged the failed exports and
  `/ready` stayed 200.

## Screenshots

| | |
|---|---|
| <a href="images/prometheus-targets.png"><img src="images/prometheus-targets.png" alt="Prometheus target health: api, cadvisor, node and prometheus, each 1/1 up" width="240"></a> | Prometheus targets: all four up |
| <a href="images/grafana-host.png"><img src="images/grafana-host.png" alt="Grafana host row: CPU, memory, disk space, disk I/O and network of the machine" width="240"></a> | Grafana, host row |
| <a href="images/grafana-containers.png"><img src="images/grafana-containers.png" alt="Grafana containers row: CPU, memory, disk and network of each container of the Compose stack" width="240"></a> | Grafana, one line per container of the stack |
| <a href="images/grafana-api.png"><img src="images/grafana-api.png" alt="Grafana API row: request rate, /predict latency, predictions running, 503 rejections, inference time, model ready" width="240"></a> | Grafana, API row |
| <a href="images/jaeger-trace.png"><img src="images/jaeger-trace.png" alt="Jaeger trace of one POST /predict: queue wait, validation, decoding, preprocessing and inference with 15 ensemble member spans" width="240"></a> | Jaeger: one `POST /predict` with its 15 member spans |

Click a screenshot for the full size. Memory and CPU of each service, startup times and the alert drill are in
[serving_measurements.md §10](serving_measurements.md#10-monitoring-stack-metrics-dashboards-traces).
