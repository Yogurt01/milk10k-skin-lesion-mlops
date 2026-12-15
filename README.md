# MILK10k skin-lesion classification: MLOps project

> **Research model, not a medical device.** It was developed for the ISIC MILK10k research benchmark; its output is
> not a diagnosis and must not be used for clinical decisions.

A skin-lesion classifier (an ensemble of 15 networks over a dermoscopic image, an optional clinical image and four
metadata fields; [`training/`](training/README.md)) served as a torch-free FastAPI service with ONNX Runtime, run
with Docker Compose together with Prometheus, Grafana and Jaeger, and tested, built and deployed by a Jenkins pipeline.

**Status:** the required parts run locally; the API also ran as 3 replicas on minikube and, in two short-lived sessions, on GKE, created with Terraform and torn down after each.

## Contents

- [Architecture](#architecture)
- [Repository structure](#repository-structure)
- [Notebooks](#notebooks)
- [Install and run on Ubuntu](#install-and-run-on-ubuntu)
- [API](#api)
- [Grading evidence](#grading-evidence)
- [Troubleshooting](#troubleshooting)
- [Licence](#licence)

## Architecture

```mermaid
flowchart LR
    client(["Client<br/>curl, serving/client.py"])
    release[("GitHub Release model-v1.0.0<br/>model package, sha256 manifest")]
    subgraph stack["Docker Compose stack, make up"]
        api["FastAPI API :8000<br/>ONNX Runtime on the CPU, 15 models"]
        pkg[("Model package<br/>read-only mount")]
        prom["Prometheus :9090<br/>alert rules"]
        exporters["node-exporter, cAdvisor<br/>host and container resources"]
        graf["Grafana :3000<br/>machine resources and API"]
        jaeger["Jaeger :16686<br/>traces with model spans"]
    end
    subgraph cicd["CI/CD"]
        repo["GitHub main"]
        jenkins["Jenkins :8081<br/>test, Terraform checks, build, deploy, smoke, parity"]
        registry[("Artifact Registry<br/>GKE test only")]
        mk["minikube, Helm chart, 3 replicas<br/>+ kube-prometheus-stack"]
        gke["GKE test cluster, Helm chart, 3 replicas<br/>torn down after each session"]
        tf["Terraform"]
    end

    client -->|"POST /predict"| api
    release -->|"make fetch-model"| pkg
    pkg --> api
    prom -->|scrape /metrics| api
    prom -->|scrape| exporters
    graf --> prom
    api -->|OTLP traces| jaeger
    repo -->|"poll every 5 min"| jenkins
    jenkins -->|"docker build, compose up"| api
    jenkins -->|"image into the node + helm upgrade"| mk
    jenkins -->|"opt-in, after approval: push"| registry
    jenkins -->|"opt-in, after approval: helm upgrade"| gke
    registry --> gke
    tf -->|creates| gke
    tf -->|creates| registry

    classDef implemented fill:#e6f4ea,stroke:#1e7e34,stroke-width:2px,color:#111111
    classDef planned fill:#ffffff,stroke:#666666,stroke-width:1px,stroke-dasharray:5 5,color:#111111
    class client,release,api,pkg,prom,exporters,graf,jaeger,repo,jenkins,mk,registry,gke,tf implemented
```

Green and solid: implemented and run. The cloud parts (Terraform, Artifact Registry, GKE) exist only during a GKE
test session and were torn down after each of the two runs. The detailed diagrams (every component, the
`POST /predict` request path, the pipeline stages and the CI network) are in [docs/architecture.md](docs/architecture.md).

## Repository structure

```text
.
├── training/             the released model package `milk10k` (code, configs, notebooks 01–07, results, model card); kept unchanged
├── notebooks/            notebook 08: ONNX export, model package, parity check (stage 4 of the notebook requirement)
├── serving/              the torch-free `milk10k_serving` package, its FastAPI app, the API image (Dockerfile) and a client
├── tests/                PyTest suite for the serving code (unit, API, parity)
├── monitoring/           Prometheus (scrape config, alert rules), Grafana (provisioned dashboard), Jaeger configuration
├── ci/                   Jenkins in its own Compose project, configured as code (plugins, JCasC, job)
├── scripts/              model download and check, smoke test, repository hygiene check, MLflow history import
├── benchmarks/           the scripts behind the serving measurements
├── docs/                 architecture, install guide, serving measurements, full parity report
├── k8s/                  Helm chart for the API on a local Kubernetes cluster (minikube), Prometheus + Grafana
│                         via Helm (monitoring/), and the step-by-step guide
├── deploy/               Terraform for a short-lived GKE test and its guide; run twice on Google Cloud and torn down
│                         after each (the second run deployed through Jenkins after an approval, with a 1-hour
│                         impersonated token, no key file)
├── compose.yaml          the local stack: API + Prometheus, node-exporter, cAdvisor, Grafana, Jaeger
├── Jenkinsfile           the pipeline: test → Terraform checks → build → deploy → smoke → parity → Kubernetes →
│                         GKE (only when asked for, after an approval)
├── Makefile              every command of this README (`make help`)
├── pyproject.toml        repository-wide tool settings (pytest, ruff)
├── .env.example          template of `.env` (settings and the Grafana password; `.env` is never committed)
├── .gitignore
└── LICENSE               MIT for the code; data and model terms in Licence below
```

## Notebooks

The four stages of the notebook requirement:

| Stage | Notebook |
|---|---|
| 1. EDA | [01_data_overview](training/notebooks/01_data_overview.ipynb), [02_eda](training/notebooks/02_eda.ipynb) |
| 2. Data processing (cleaning, split) | [03_preprocessing_and_features](training/notebooks/03_preprocessing_and_features.ipynb) (folds built in 01) |
| 3. Modeling (training and evaluation) | [04_modeling_and_training](training/notebooks/04_modeling_and_training.ipynb), [05_evaluation](training/notebooks/05_evaluation.ipynb), [06_experiments_summary](training/notebooks/06_experiments_summary.ipynb) |
| 4. Prepare for deployment | [07_inference](training/notebooks/07_inference.ipynb) (inference and parity), [08_export_for_deployment](notebooks/08_export_for_deployment.ipynb) (ONNX export and model package) |

The notebooks are stored with their outputs, so they can be read on GitHub without running them. Running them needs
the MILK10k data and the checkpoints ([training/README.md](training/README.md#quick-start),
[notebooks/README.md](notebooks/README.md)).

**Run history in MLflow (optional, local only).** The training runs were not tracked with MLflow while they ran.
Afterwards, [`scripts/mlflow_import.py`](scripts/mlflow_import.py) imports their recorded history (the 37 runs of
[`experiments_scores.csv`](training/results/experiments_scores.csv), the per-epoch curves of the 15 fold runs, the
final config and metrics) into a local SQLite store. Release 1.0.0 is registered as a model version whose source is
the [GitHub Release](https://github.com/Yogurt01/milk10k-skin-lesion-mlops/releases/tag/model-v1.0.0) (catalogue
entry only, no model files in the store). `make mlflow-import` creates its own venv and the store in
`artifacts/mlflow/` (gitignored; a second run adds nothing), and `make mlflow-ui` opens the UI on `127.0.0.1:5000`
until Ctrl-C. Nothing runs in the background, and the stack, Jenkins and Kubernetes do not use it.

## Install and run on Ubuntu

### Prerequisites

Ubuntu with Docker Engine and its Compose plugin, your user in the `docker` group, `git`, `make`, `curl`, `python3`
and [uv](https://docs.astral.sh/uv/) for the tests. Step-by-step commands, and the reference machine all numbers come
from (Ubuntu 26.04 LTS, 16 GB RAM, 16 CPU threads, Docker 29.9.3, Compose v5.7.1):
[docs/install-ubuntu.md](docs/install-ubuntu.md).

### Memory budget: what runs together and what runs separately

Measured on the reference machine (16 GB RAM, 14 GiB usable; the desktop with a browser and an editor was open, so
"available" is what was left for the project). Memory is `docker stats` unless a row says otherwise; "available" is
`free` on the host at the same time.

| Configuration | Memory of the project | Host available | Runs together? | Source |
|---|---|---|---|---|
| Compose: API alone (1 container, limit 3 GiB) | 1.80 GiB idle; 2.15 GiB under 2 parallel requests | n/a | part of the stack below | [measurements §10](docs/serving_measurements.md#10-monitoring-stack-metrics-dashboards-traces-m6b-2026-11-15) |
| Compose: API + Prometheus, Grafana, cAdvisor, node-exporter, Jaeger | 2.16 GiB idle, 2.47 GiB under 2 parallel requests | 6.0 GiB idle, 5.7 GiB under load | yes: the whole stack fits next to the desktop | [measurements §10](docs/serving_measurements.md#10-monitoring-stack-metrics-dashboards-traces-m6b-2026-11-15) |
| Compose stack + nginx (profile `proxy`) | nginx 4.7 MiB idle, at most 16.8 MiB under 2 parallel requests through nginx; peak 83.5 MiB of its 128 MiB limit with three 21 MiB uploads at once (63.0 MiB of it the upload temp files); the 7 containers 2.74 GiB idle, 2.75 GiB under load (API 2.25 GiB after the upload tests) | 6.4 GiB idle, 6.3 GiB under load | yes | measurement notes, 2026-12-15 |
| Compose stack + nginx + a second API replica (profile `lb`) | 4.53 GiB idle (APIs 2.01 and 2.03 GiB, nginx 14.6 MiB); at most 4.86 GiB under 2 parallel requests through nginx (APIs 2.18 and 2.19 GiB) | 4.9 GiB idle, at least 4.6 GiB under load | yes, without Jenkins (not measured with it) | measurement notes, 2026-12-15 |
| Jenkins alone (limit 2 GiB, swap 0) | 541 MiB idle; 1,300 MiB peak during a build (1,141 MiB anonymous); 419 to 431 MiB idle right after a start | 8.7 to 8.8 GiB idle right after a start | yes, alone or with Compose (next row) | measurement notes, 2026-11-19; start figures 2026-12-15 |
| Compose stack + Jenkins | 563 MiB for Jenkins idle with the stack up; idle after a pipeline build: the stack's 6 containers 2.40 to 2.41 GiB (API 2.01 GiB) and Jenkins 830 to 847 MiB | 5.4 GiB idle; at least 5.36 GiB during a build; 6.2 to 6.3 GiB idle after a build | yes, on this machine, with other applications closed | measurement notes, 2026-11-19; after-build figures 2026-12-15 |
| minikube, 1 API replica (node container capped at 8 GiB) | 2.65 GiB | 9.3 GiB | alone; Compose and Jenkins stopped | guide run from a fresh clone, 2026-11-26 |
| minikube, 1 replica + Prometheus and Grafana (Helm) | 3.73 to 3.86 GiB | 8.2 to 8.3 GiB | alone; the supported monitoring run | guide run from a fresh clone, 2026-11-26 |
| minikube, 3 API replicas | 6.34 GiB (5.12 GiB peak during the deployment) | 5.5 GiB | alone; Compose and Jenkins stopped | guide run from a fresh clone, 2026-11-26 |
| minikube, 3 replicas + monitoring | does not fit: memory ran out, swap rose to 3.9 of 4.0 GiB and the kernel killed the small monitoring Pods | 1.2 GiB | no | measurement notes, 2026-11-25 |
| minikube + Compose + Jenkins | does not fit: swap reached 2.9 GiB in one pipeline run | n/a | no | measurement notes, 2026-11-21 |

Rows that name "measurement notes" or a guide run come from the author's measurement records (kept outside this
repository), with the date of the run; the numbers are not repeated in the guides.

What this means: Compose and Jenkins can run together; the Kubernetes cluster runs on its own (stop Compose and
Jenkins first, `make k8s-stop` when done) with 1 replica when the monitoring is installed, and with 3 replicas only
without it. The GKE runs use the cloud's memory, not the laptop's.

### Get the code

```bash
git clone https://github.com/Yogurt01/milk10k-skin-lesion-mlops.git
cd milk10k-skin-lesion-mlops
```

### Run the stack with Docker Compose

Needs Docker with Compose v2, `curl` and `python3`. From the repository root:

```bash
make up      # creates .env (random Grafana password) if missing, downloads the model package (~1.4 GB, once;
             # sha256-checked), builds the API image, starts the stack and waits until every service is healthy
curl -s localhost:8000/ready
make down    # stops it (Prometheus and Grafana data volumes are kept; `docker compose down -v` removes them)
```

Optional extension: nginx in front of the API, next to it; the API stays on port 8000. nginx buffers each
upload in a 64 MiB tmpfs (memory, so images are never written to disk): about 3 maximum-size (21 MiB) uploads fit in
flight, more get a 500; real uploads are far smaller.

```bash
make up-proxy   # as make up, plus nginx on 127.0.0.1:8080 (Compose profile proxy)
make up-lb      # as make up-proxy, plus a second API replica behind nginx (profile lb; about 2 GiB more)
curl -s localhost:8080/ready
```

`make up` runs `docker compose up -d --build --wait` after creating `.env` and fetching the model package (`up-proxy`
and `up-lb` add `--profile proxy` or `--profile lb`); `make down` runs `docker compose --profile proxy --profile lb down`,
which also stops nginx and the second replica (checked in the [Makefile](Makefile) targets `up`, `up-proxy`, `up-lb`
and `down`).

| Service | URL (127.0.0.1 only) | What |
|---|---|---|
| API | http://localhost:8000 | `/health`, `/ready`, `/predict`, `/metrics`, `/docs` |
| Prometheus | http://localhost:9090 | scrapes the API, node-exporter, cAdvisor and itself; alert rules at `/alerts` |
| Grafana | http://localhost:3000 | dashboard "MILK10k: machine resources and API"; user `admin`, password = `GRAFANA_ADMIN_PASSWORD` in `.env` |
| Jaeger | http://localhost:16686 | traces of `/predict` (service `milk10k-api`) |
| nginx (optional) | http://localhost:8080 | only with `make up-proxy` or `make up-lb`: the API's paths except `/metrics`; 413 above 21 MiB, 429 above 10 requests/s with a burst of 20 on `/predict`; `GET /openapi.json` cached for 1 minute (`X-Cache-Status`), `/predict` never cached; in profile `lb` requests reach both API replicas (not in strict alternation). Config: [nginx/nginx.conf](nginx/nginx.conf) |

- **Model download:** `make up` runs `scripts/fetch_model.sh`, which downloads the model package from the GitHub Release [`model-v1.0.0`](https://github.com/Yogurt01/milk10k-skin-lesion-mlops/releases/tag/model-v1.0.0) into `artifacts/model_package/final-P1a-kg-onnx/`. Interrupted downloads resume; files already verified are skipped.
- **Model files:** the model package (CC BY-NC 4.0, non-commercial) is not in the image. Compose mounts it read-only.
- **Network:** the API listens on `127.0.0.1:8000` only (nginx, when started, on `127.0.0.1:8080`).
- **Settings:** `.env` (gitignored; template `.env.example`). `make env` creates it with a random Grafana admin password;
  Compose refuses to start without one (no `admin/admin` fallback).
- **Monitoring configuration:** [`monitoring/`](monitoring/) (Prometheus scrape config and alert rules, Grafana
  provisioning and dashboard, Jaeger configuration). node-exporter and cAdvisor read host folders read-only; cAdvisor
  also reads the Docker and containerd sockets to name containers, which gives it control over Docker (see
  `compose.yaml`).

### Tests

```bash
make setup    # serving venv in serving/.venv with uv (Python 3.12, pinned requirements)
make test     # fast tests: unit and API, no model package needed
make lint     # ruff
```

The parity tests compare the API with the stored reference predictions of the released model (tolerance 0.002 per
probability). They need six sample lesions from the MILK10k test set, which are dataset images and never in git. With
the dataset downloaded from the [ISIC Archive](https://challenge.isic-archive.com/data/#milk10k) and prepared as in
[training/data/README.md](training/data/README.md) (a folder with `test_metadata.csv`, `test/derm/`,
`test/clinical/`):

```bash
make sample SAMPLE_DATA_DIR=/path/to/prepared/milk10k   # copies the 6 sample lesions into training/sample/ (gitignored)
make test-all         # every test, incl. parity in-process and through HTTP
make test-container   # parity through HTTP against the running stack from make up
```

All 479 test lesions through the API: [docs/parity_full.md](docs/parity_full.md) (479 / 479 within the tolerance).

### CI with Jenkins

A local Jenkins (Compose project `milk10k-ci`, UI on http://127.0.0.1:8081) runs the [Jenkinsfile](Jenkinsfile) on
every push to `main`: unit tests ‖ lint ‖ hygiene → build the API image → deploy with Compose → smoke test → parity
on the deployed API. Setup (`make ci-up`), security notes and pitfalls: [ci/README.md](ci/README.md).

## API

FastAPI service in [`serving/`](serving/) (`milk10k_serving.api`). Start it from the repository root with
`make serve` (port 8000; settings from environment variables, see [`.env.example`](.env.example)). The model package
loads in the background, so `/ready` turns 200 a few seconds after start. Interactive docs: `http://localhost:8000/docs`.

| Endpoint | Purpose |
|---|---|
| `GET /health` | Liveness: always 200 while the process runs (also while loading and under overload) |
| `GET /ready` | Readiness: 200 once the model is loaded and verified, 503 while loading or after a failed load |
| `POST /predict` | One lesion: dermoscopic image (required), clinical image (optional), metadata → P(malignant), 11 class probabilities, diagnosis, `disclaimer` |
| `GET /metrics` | Prometheus metrics: requests by route template / method / status, latency histogram, running and waiting predictions, 503-busy rejections, model readiness and load time, stage durations, P(malignant) histogram |
| `GET /docs`, `GET /openapi.json` | OpenAPI documentation, including the allowed metadata values once the model is loaded |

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

Python client (standard library only): `python3 serving/client.py ISIC_0145429` prints the diagnosis, P(malignant)
and the disclaimer for a sample lesion (`--base-url`, `--sample-dir` to change the defaults).

**Form fields of `/predict`:** `derm_image` (required), `clinical_image` (optional; a missing or undecodable clinical
image is treated as missing), `sex` and `fitzpatrick_type` (required), `age_approx` (0-120) and
`anatomical_site_general` (optional: omitted or empty is encoded as missing and listed in `metadata_missing`).
Allowed values come from the model package's `tabular_encoding.json`.

| Status | When |
|---|---|
| 200 | Prediction; `disclaimer` is always present |
| 400 | The body is not parseable multipart form data |
| 413 | The body is larger than two images at `MAX_UPLOAD_MB` plus 1 MB (from `Content-Length`), or one image is larger than `MAX_UPLOAD_MB` |
| 422 | `sex` or `fitzpatrick_type` missing; a value outside the allowed set; dermoscopic image missing, empty or not decodable; an image above `OPENCV_IO_MAX_IMAGE_PIXELS` decoded pixels |
| 499 | Never received by a client: the client disconnected while its request was queued, so the prediction was skipped; only logged and counted in `/metrics` |
| 503 | Model loading (`Retry-After`) or failed to load; or server busy (`Retry-After`) |
| 500 | Unexpected error; generic message only |

- **Validation order:** readiness is checked before field validation, so while the model is not ready every
  `/predict` gets 503, even one with an invalid field.
- **Overload:** at most `MAX_CONCURRENT_PREDICTIONS` predictions run at once and `MAX_QUEUED_PREDICTIONS` more wait;
  further requests get 503 with `Retry-After` at once. Overload is not "not ready": `/ready` stays 200.
- **Tracing:** with `OTEL_EXPORTER_OTLP_ENDPOINT` set (the Compose stack sets `http://jaeger:4318`), each `/predict`
  becomes one trace: server span, `queue_wait`, `validate_input`, `decode`, `preprocess`, `inference` (one span per
  ensemble member) and `assemble_response`. Spans carry counts and flags, never images or metadata values. A stopped
  Jaeger never breaks `/predict`.
- **Request ids:** every response carries `X-Request-ID` (the client's value if it is 1-64 characters of
  `[A-Za-z0-9._:-]`, otherwise a generated one); the server's log lines for that request carry it too. Logs contain
  ids, sizes, status and latency, never images or metadata values.

## Grading evidence

| Item | Evidence | Screenshot |
|---|---|---|
| Python 5% | Packaged code: [`serving/`](serving/) (`milk10k_serving`, [pyproject.toml](serving/pyproject.toml)) and [`training/`](training/) (`milk10k`); notebooks: [Notebooks](#notebooks) | — |
| Ubuntu 5% | [Install and run on Ubuntu](#install-and-run-on-ubuntu), [docs/install-ubuntu.md](docs/install-ubuntu.md), [Troubleshooting](#troubleshooting) | — |
| FastAPI 5% | [`api.py`](serving/src/milk10k_serving/api.py); endpoints in [API](#api); OpenAPI at `/docs` | — |
| PyTest in CI/CD 5% | [`tests/`](tests/README.md); stage Test of the [Jenkinsfile](Jenkinsfile) (JUnit report, coverage at least 90 %) | <a href="docs/images/jenkins-tests.png"><img src="docs/images/jenkins-tests.png" alt="Jenkins test result of build 11: 158 tests in 12 test modules, all passed" width="240"></a> |
| Docker Compose 10% | [compose.yaml](compose.yaml); one command: `make up` ([Run the stack](#run-the-stack-with-docker-compose)) | <a href="docs/images/grafana-containers.png"><img src="docs/images/grafana-containers.png" alt="Grafana containers row: CPU, memory, disk and network of each container of the Compose stack" width="240"></a> |
| Prometheus 5% | [`metrics.py`](serving/src/milk10k_serving/metrics.py) (`/metrics`); [monitoring/prometheus/](monitoring/prometheus/) (scrape config, alert rules with unit tests) | <a href="docs/images/prometheus-targets.png"><img src="docs/images/prometheus-targets.png" alt="Prometheus target health: api, cadvisor, node and prometheus, each 1/1 up" width="240"></a> |
| Grafana: machine resources 5% | [monitoring/grafana/](monitoring/grafana/): provisioned dashboard with host CPU, memory, disk and network, per-container resources and API panels | <a href="docs/images/grafana-host.png"><img src="docs/images/grafana-host.png" alt="Grafana host row: CPU, memory, disk space, disk I/O and network of the machine" width="240"></a><br><a href="docs/images/grafana-api.png"><img src="docs/images/grafana-api.png" alt="Grafana API row: request rate, /predict latency, predictions running, 503 rejections, inference time, model ready" width="240"></a> |
| Jaeger with OpenTelemetry 5% | [`tracing.py`](serving/src/milk10k_serving/tracing.py): one trace per `/predict` with spans for decoding, preprocessing and each model's inference; [monitoring/jaeger/](monitoring/jaeger/config.yaml) | <a href="docs/images/jaeger-trace.png"><img src="docs/images/jaeger-trace.png" alt="Jaeger trace of one POST /predict: queue wait, validation, decoding, preprocessing and inference with 15 ensemble member spans" width="240"></a> |
| Jenkins 5% | [Jenkinsfile](Jenkinsfile) (test → Terraform checks → build → deploy → smoke → parity, then a Kubernetes deploy of the same image; a GKE deploy only when a build asks for it, after an approval); Jenkins as code in [ci/](ci/README.md) | <a href="docs/images/jenkins-pipeline.png"><img src="docs/images/jenkins-pipeline.png" alt="Jenkins build 11 started by an SCM change: checkout, setup, test, build, deploy, smoke, parity, all green" width="240"></a><br><a href="docs/images/jenkins-k8s-stage.png"><img src="docs/images/jenkins-k8s-stage.png" alt="Jenkins build 15 started by an SCM change: every stage green including Kubernetes, whose steps check, load, deploy, test and cleanup all passed in 22 seconds" width="240"></a><br><a href="docs/images/ci-terraform-stage.png"><img src="docs/images/ci-terraform-stage.png" alt="Jenkins build 26 started by an SCM change (polling): the Terraform stage green between Test and Build in 3 seconds; Kubernetes unstable because minikube was stopped, GKE deploy skipped" width="240"></a> |
| Extra (not graded): daily scheduled build | `cron('H 2 * * *')` in the `triggers` of the [Jenkinsfile](Jenkinsfile) and of the job definition [ci/jenkins/jobs.groovy](ci/jenkins/jobs.groovy): one full build a day between 02:00 and 02:59 UTC (Jenkins' clock), only while Jenkins is running. Build 31 was started by timer on 2026-12-15 at 02:51:02 UTC (09:51 UTC+7) and took 59 s; unstable only because the local cluster was stopped, tests with no failures | <a href="docs/images/ci-scheduled-build.png"><img src="docs/images/ci-scheduled-build.png" alt="Jenkins build 31 started by timer on 2026-12-15 at 02:51:02 UTC: took 59 seconds, tests with no failures; unstable only because the local cluster was stopped" width="240"></a> |
| Practical 30%: correct results | Parity tests [test_predictor_parity.py](tests/test_predictor_parity.py) (in-process) and [test_http_parity.py](tests/test_http_parity.py) (HTTP), run by the Jenkins Parity stage against the deployed image; all 479 test lesions: [docs/parity_full.md](docs/parity_full.md) | <a href="docs/images/jenkins-tests.png"><img src="docs/images/jenkins-tests.png" alt="Jenkins test result of build 11: 158 tests passed, 0 failed, including the HTTP parity test against the deployed image" width="240"></a> |
| Bonus: API on Kubernetes with 3 replicas 5% (local cluster) | Helm chart [k8s/milk10k-api/](k8s/milk10k-api/) (`replicaCount: 3`, probes, requests and limits, sha256 check of the model in an init container), run on a local minikube cluster with `make k8s-deploy`: [k8s/README.md](k8s/README.md#what-was-checked) (spread over the Pods, parity, self-healing, rolling update). The screenshots of 3 replicas are from that run by hand. Jenkins deploys each build to the same cluster with 1 replica next to the Compose stack and rolls back a failed deploy ([ci/README.md](ci/README.md#the-kubernetes-stage); the Pod from a polling build, and the rollback drill). Prometheus on the cluster scrapes each of the 3 replicas (last screenshot; next row). Step-by-step guide from an empty machine to 3 replicas and monitoring: [k8s/README.md](k8s/README.md), followed end to end from a fresh clone on a new cluster | <a href="docs/images/k8s-pods.png"><img src="docs/images/k8s-pods.png" alt="kubectl get deploy,pods: deployment milk10k-api 3/3 ready, three pods running with 0 restarts on image milk10k-api:local-20e7dcf" width="240"></a><br><a href="docs/images/k8s-spread.png"><img src="docs/images/k8s-spread.png" alt="Requests counted in each pod's log: 6, 9 and 5 of 20 new connections to the Service" width="240"></a><br><a href="docs/images/k8s-verify-model.png"><img src="docs/images/k8s-verify-model.png" alt="Init container log of each of the three pods: sha256 check passed, 18 files match manifest.json" width="240"></a><br><a href="docs/images/k8s-describe.png"><img src="docs/images/k8s-describe.png" alt="kubectl describe pod, filtered: restart count 0, requests and limits, startup, readiness and liveness probes, QoS class Burstable" width="240"></a><br><a href="docs/images/helm-list.png"><img src="docs/images/helm-list.png" alt="helm list: release milk10k-api in namespace milk10k, revision 8, deployed, chart milk10k-api-0.1.0, app version 0.1.0" width="240"></a><br><a href="docs/images/k8s-pods-ci.png"><img src="docs/images/k8s-pods-ci.png" alt="kubectl get deploy,pods after the Jenkins deploy of build 15: deployment milk10k-api 1/1 on image milk10k-api:15-3834354, one pod running with 0 restarts" width="240"></a><br><a href="docs/images/jenkins-k8s-bad-tag.png"><img src="docs/images/jenkins-k8s-bad-tag.png" alt="Jenkins drill with a wrong image tag 99-0000000: stage Kubernetes failed, Helm reports UPGRADE FAILED and rolled back to the previous release" width="240"></a><br><a href="docs/images/k8s-prom-targets.png"><img src="docs/images/k8s-prom-targets.png" alt="Prometheus target health: scrape pool serviceMonitor/milk10k/milk10k-api/0 with 3 of 3 API targets up, one per pod, job api, namespace milk10k" width="240"></a> |
| Bonus: Prometheus + Grafana on Kubernetes with Helm 5% (local cluster) | Helm release `kps` of kube-prometheus-stack 93.10.0 (pinned by version and digest) with the values file [k8s/monitoring/values-kube-prometheus-stack.yaml](k8s/monitoring/values-kube-prometheus-stack.yaml), installed with `make k8s-monitoring`; the API chart's ServiceMonitor (one target per Pod), the API dashboard as a ConfigMap and the Compose alert rules as a PrometheusRule ([k8s/monitoring/](k8s/monitoring/)); guide and checks: [k8s/README.md](k8s/README.md#4-monitoring-prometheus-and-grafana). On the 16 GB reference laptop 3 replicas and monitoring do not run together for long: the 3-target screenshot and the alert drill were taken with Grafana stopped, the Grafana screenshots with 2 replicas | <a href="docs/images/helm-list-monitoring.png"><img src="docs/images/helm-list-monitoring.png" alt="helm list -A: release kps in namespace monitoring, chart kube-prometheus-stack-93.10.0, app version v0.95.2, deployed; release milk10k-api in namespace milk10k, revision 28, deployed" width="240"></a><br><a href="docs/images/k8s-monitoring-pods.png"><img src="docs/images/k8s-monitoring-pods.png" alt="Pods in namespace monitoring: Grafana 3/3, Prometheus Operator, kube-state-metrics, node-exporter 1/1 and Prometheus 2/2, all running" width="240"></a><br><a href="docs/images/k8s-grafana-api.png"><img src="docs/images/k8s-grafana-api.png" alt="Grafana dashboard MILK10k: API on Kubernetes, namespace milk10k, last 15 minutes: request rate, requests per pod, latency, inference time, 2 API targets up, CPU and memory per pod against the limit" width="240"></a><br><a href="docs/images/k8s-grafana-pods.png"><img src="docs/images/k8s-grafana-pods.png" alt="Grafana default dashboard Kubernetes / Compute Resources / Namespace (Pods) for milk10k: CPU and memory of the API pods against requests and limits, about 2 GiB per pod" width="240"></a><br><a href="docs/images/k8s-alert-firing.png"><img src="docs/images/k8s-alert-firing.png" alt="Prometheus alerts page, rule group milk10k-api: ApiDown firing with labels job api and severity critical after the API was scaled to 0; the other three rules inactive" width="240"></a> |
| Bonus: Cloud 10% (GKE with Terraform) | Terraform in [deploy/terraform/](deploy/terraform/) (APIs, image registry, private model bucket, node and CI service accounts with no key file, zonal Standard cluster with 2 nodes, budget alert; local state) and the guide with the measured results [deploy/README.md](deploy/README.md). Run twice by hand, each time torn down and the project deleted. 30 Nov: 17 resources; the same Helm chart with 3 replicas, the model copied from the private bucket through Workload Identity and checked by sha256 in every Pod; smoke and parity on GKE; Prometheus and Grafana with kube-prometheus-stack; the API reached from outside only through a load balancer limited to one address; cost from the bill about 38k VND ($1.47) before credits. 3 Dec: 22 resources; Jenkins deployed a build to GKE after an approval, with a 1-hour impersonated token: push, Helm upgrade, smoke and parity on a GKE Pod ([deploy/README.md](deploy/README.md#second-session-jenkins-deploys-to-gke-behind-an-approval-56-december)); cost from the Cloud Billing report (grouped by service, account currency VND): about 19k VND before credit (Compute Engine 13,051; Kubernetes Engine 5,232; Networking 1,049; Artifact Registry 0; total 19,332), 0 after credit (shown as "Other savings" in the report). The Terraform code is checked in Jenkins on every build ([ci/README.md](ci/README.md#the-pipeline)) | <a href="docs/images/gke-pods.png"><img src="docs/images/gke-pods.png" alt="GKE, 30 November: deployment milk10k-api 3 of 3, three Pods running on the two nodes, no restarts" width="240"></a><br><a href="docs/images/gke-ci-stages.png"><img src="docs/images/gke-ci-stages.png" alt="Jenkins build 22 started with DEPLOY_GKE: the GKE deploy stage green after the approval; Kubernetes unstable because minikube was stopped" width="240"></a><br><a href="docs/images/gke-teardown.png"><img src="docs/images/gke-teardown.png" alt="After make gke-down: the leftover check finds 0 clusters, VMs, disks, forwarding rules, registries and buckets" width="240"></a><br><a href="docs/images/gke-project-deleted.png"><img src="docs/images/gke-project-deleted.png" alt="The test project after deletion: lifecycle state DELETE_REQUESTED" width="240"></a> |
| Extra (not graded): MLflow run history | Imported after training, not tracked live: [scripts/mlflow_import.py](scripts/mlflow_import.py) reads the recorded history in [training/results/](training/results/) into a local MLflow store (37 runs; the per-epoch curves of the 15 fold runs, nested under their seed runs). Model version 1 is tagged release 1.0.0 and points at the GitHub Release; no weights are copied. `make mlflow-import`, then `make mlflow-ui` (127.0.0.1 only, on demand): [Run history in MLflow](#notebooks) | <a href="docs/images/mlflow-runs.png"><img src="docs/images/mlflow-runs.png" alt="MLflow 3.18.0, experiment milk10k-run-history, run P1a-kg-noiseoff-s42: description says it was imported after training and MLflow did not track the runs live, created by milk10k-import, status Finished, 11 metrics and the OOF file reference" width="240"></a><br><a href="docs/images/mlflow-model-version.png"><img src="docs/images/mlflow-model-version.png" alt="MLflow model registry: model milk10k with the disclaimer and the CC BY-NC 4.0 licence, version 1 tagged release 1.0.0 with the GitHub Release URL, the manifest sha256 and OOF score 0.6505" width="240"></a> |

Screenshots from the reference machine, added to the repository on 2026-11-20, 2026-11-21, 2026-11-26, 2026-11-27, 2026-11-30, 2026-12-03 and 2026-12-15 (the dates of the commits that added them); click one for the full size.

## Troubleshooting

| Problem | Check | What to look for |
|---|---|---|
| `make up` fails with "port is already allocated" | `ss -tlnp` | Something else listens on 127.0.0.1 port 8000, 9090, 3000 or 16686 (8081 for Jenkins). Processes of other users, such as `docker-proxy`, are only named with `sudo` |
| `permission denied` on `/var/run/docker.sock` | `id -nG` | `docker` is missing: see [Docker without sudo](docs/install-ubuntu.md#docker-without-sudo), then log in again |
| A container restarts or is unhealthy | `docker compose ps`, then `docker compose logs api` | The API waits for its model package; `/ready` explains a failed load |
| The Docker daemon misbehaves | `journalctl -u docker --since '-10 min' --no-pager` | Errors from `dockerd` (readable for members of the `adm` group or with `sudo`) |
| Out of memory, the machine slows down | `free -h`, `top -bn1 \| head -12` | `available` must leave room for the stack (about 2.4 GiB); otherwise close applications before `make up` |
| Out of disk | `df -h /`, `docker system df` | Images and build cache take several GB. Remove only this project's images (`docker image ls milk10k-api`) |

## Licence

- **Code:** MIT, see [LICENSE](LICENSE).
- **MILK10k data:** [ISIC Archive MILK10k](https://challenge.isic-archive.com/data/#milk10k), CC BY-NC 4.0,
  attribution "MILK study team". The images and metadata are not included in this repository.
- **Checkpoints and model package:** derived from the MILK10k data, so they may be used and shared for
  **non-commercial purposes only**, under compatible terms. They are not stored in git.
- **Pretrained initialisation:** the `timm/resnet18.a1_in1k` weights are Apache-2.0.
