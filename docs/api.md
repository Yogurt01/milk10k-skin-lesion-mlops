# The API

> **Research model, not a medical device.** Its output is not a diagnosis and must not be used for clinical decisions.
> Every prediction carries a `disclaimer` field that says so.

A FastAPI service in [`serving/`](../serving/README.md) (`milk10k_serving.api`). It runs the 15-member ONNX ensemble
on the CPU, without torch. Start it from the repository root with `make serve` (port 8000; settings from environment
variables, see [`.env.example`](../.env.example)), or as part of the [Compose stack](compose-stack.md). The model
package loads in the background, so `/ready` turns 200 a few seconds after start. Interactive docs are at
`http://localhost:8000/docs`.

## Endpoints

| Endpoint | Purpose |
|---|---|
| `GET /health` | Liveness: always 200 while the process runs (also while loading and under overload) |
| `GET /ready` | Readiness: 200 once the model is loaded and verified, 503 while loading or after a failed load |
| `POST /predict` | One lesion: dermoscopic image (required), clinical image (optional), metadata → P(malignant), 11 class probabilities, diagnosis, `disclaimer` |
| `GET /metrics` | Prometheus metrics: requests by route template / method / status, latency histogram, running and waiting predictions, 503-busy rejections, model readiness and load time, stage durations, P(malignant) histogram |
| `GET /docs`, `GET /openapi.json` | OpenAPI documentation, including the allowed metadata values once the model is loaded |

## Examples

```bash
curl -s localhost:8000/health
# {"status":"ok"}

curl -s localhost:8000/ready
# {"status":"ready","model":"final-P1a-kg-onnx","model_version":"1.0.0","load_seconds":3.27}

# Images from the sample lesions (built by training/sample/make_sample.py; not in git)
curl -s -X POST localhost:8000/predict \
  -H 'X-Request-ID: readme-example-1' \
  -F derm_image=@training/sample/images/test/derm/ISIC_0145429.jpg \
  -F clinical_image=@training/sample/images/test/clinical/ISIC_7021698.jpg \
  -F age_approx=60 -F sex=male -F anatomical_site_general=head/neck -F fitzpatrick_type=5
# {"p_malignant":0.8439921140670776,"probabilities":{"AKIEC":0.1065...,"SCCKA":0.5778...,...},"diagnosis":"SCCKA",
#  "clinical_image_used":true,"model":"final-P1a-kg-onnx","model_version":"1.0.0","metadata_missing":[],
#  "disclaimer":"Research model for the ISIC MILK10k benchmark, not a medical device. ..."}

curl -s localhost:8000/openapi.json | python3 -m json.tool | head
```

The sample lesions come from `make sample` ([testing.md](testing.md#parity-tests)). A Python client that uses only
the standard library is included: `python3 serving/client.py ISIC_0145429` prints the diagnosis, P(malignant) and
the disclaimer for a sample lesion. `--base-url` and `--sample-dir` change the defaults.

## Form fields of `/predict`

| Field | Required | Notes |
|---|---|---|
| `derm_image` | yes | the dermoscopic image |
| `clinical_image` | no | a missing or undecodable clinical image is treated as missing |
| `sex`, `fitzpatrick_type` | yes | |
| `age_approx` | no | 0-120 |
| `anatomical_site_general` | no | |

An omitted or empty optional field is encoded as missing and listed in `metadata_missing`. The allowed values come
from the model package's `tabular_encoding.json`.

## Status codes

| Status | When |
|---|---|
| 200 | Prediction; `disclaimer` is always present |
| 400 | The body is not parseable multipart form data |
| 413 | The body is larger than two images at `MAX_UPLOAD_MB` plus 1 MB (from `Content-Length`), or one image is larger than `MAX_UPLOAD_MB` |
| 422 | `sex` or `fitzpatrick_type` missing; a value outside the allowed set; dermoscopic image missing, empty or not decodable; an image above `OPENCV_IO_MAX_IMAGE_PIXELS` decoded pixels |
| 499 | Never received by a client: the client disconnected while its request was queued, so the prediction was skipped; only logged and counted in `/metrics` |
| 503 | Model loading (`Retry-After`) or failed to load; or server busy (`Retry-After`) |
| 500 | Unexpected error; generic message only |

Readiness is checked before field validation. While the model is not ready, every `/predict` gets 503, even one with
an invalid field. The full request path, step by step, is the sequence diagram in
[architecture.md](architecture.md#2-post-predict-request-path).

## Behaviour under load

- **Overload:** at most `MAX_CONCURRENT_PREDICTIONS` predictions run at once and `MAX_QUEUED_PREDICTIONS` more wait.
  Further requests get 503 with `Retry-After` at once. Overload is not "not ready": `/ready` stays 200.
- **Defaults:** 2 running and 8 queued. With 15 parallel requests, 10 got 200 (the slowest in 5.02 s) and 5 got 503
  within 0.05 s, while `/health` kept answering in about 3 ms
  ([serving_measurements.md §7](serving_measurements.md#7-concurrency-through-the-api), which also explains the choice).

## Tracing and logs

- **Tracing:** with `OTEL_EXPORTER_OTLP_ENDPOINT` set (the Compose stack sets `http://jaeger:4318`), each `/predict`
  becomes one trace: server span, `queue_wait`, `validate_input`, `decode`, `preprocess`, `inference` (one span per
  ensemble member) and `assemble_response`. Spans carry counts and flags, never images or metadata values. A stopped
  Jaeger never breaks `/predict`. A trace is shown in [monitoring.md](monitoring.md#jaeger).
- **Request ids:** every response carries `X-Request-ID`: the client's value if it is 1-64 characters of
  `[A-Za-z0-9._:-]`, otherwise a generated one. The server's log lines for that request carry it too.
- **Logs:** they contain ids, sizes, status and latency, never images or metadata values.
