# MILK10k skin-lesion classification: MLOps project

> **Research model, not a medical device.** It was developed for the ISIC MILK10k research benchmark; its output is
> not a diagnosis and must not be used for clinical decisions.

A skin-lesion classifier served as an API. The model is an ensemble of 15 networks: it reads a dermoscopic image, an
optional clinical image and four metadata fields, and returns P(malignant) and 11 class probabilities. A FastAPI
service runs it with ONNX Runtime on the CPU, without torch. `make up` starts it with Prometheus, Grafana and Jaeger;
a local Jenkins tests, builds and deploys every push to `main`. The API also ran as 3 replicas on minikube, and twice
on a short-lived GKE cluster that Terraform created and tore down. This is the final project of an MLOps course.

Contents: [Architecture](#architecture) · [Components](#components) · [Quick start](#quick-start) · [Tests](#tests) · [Repository layout](#repository-layout) · [Documentation](#documentation) · [Known limitations](#known-limitations) · [Licence](#licence)

## Architecture

![Architecture overview: model lifecycle, Docker Compose serving and observability stack, and delivery to local Kubernetes and Google Cloud](docs/diagrams/overview.svg)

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

Every box was built and run. The cloud parts exist only during a GKE test and were torn down after each of the two
runs. The detailed diagrams are in [docs/architecture.md](docs/architecture.md).

## Components

| Component | What it is | Doc |
|---|---|---|
| Model | 15 fusion networks with two ResNet18 encoders each (3 seeds × 5 folds), out-of-fold score 0.6505; run history in MLflow | [docs/model.md](docs/model.md) |
| Model package | 15 ONNX files with a sha256 manifest, published as the GitHub Release `model-v1.0.0` | [docs/compose-stack.md](docs/compose-stack.md#model-download) |
| API | FastAPI: `/health`, `/ready`, `/predict`, `/metrics`; a limit on concurrent predictions, request ids | [docs/api.md](docs/api.md) |
| Compose stack | The API and five monitoring services from one `compose.yaml`; nginx and a second replica as optional profiles | [docs/compose-stack.md](docs/compose-stack.md) |
| Monitoring | Prometheus with 4 alert rules, a Grafana dashboard (host, containers, API), Jaeger traces with a span per model | [docs/monitoring.md](docs/monitoring.md) |
| Tests | PyTest unit and API tests, and parity against the released model's predictions (tolerance 0.002) | [docs/testing.md](docs/testing.md) |
| CI/CD | Jenkins configured as code: test, Terraform checks, build, deploy, smoke, parity, Kubernetes, optional GKE | [docs/ci-cd.md](docs/ci-cd.md) |
| Kubernetes | Helm chart with 3 replicas on minikube, Prometheus and Grafana from kube-prometheus-stack | [docs/kubernetes.md](docs/kubernetes.md) |
| Cloud | Terraform for a zonal GKE cluster, a registry and a private model bucket; run twice, then deleted | [docs/cloud-gke.md](docs/cloud-gke.md) |

## Quick start

You need Ubuntu with Docker Engine and its Compose plugin, your user in the `docker` group, `git`, `make`, `curl`,
`python3`, and [uv](https://docs.astral.sh/uv/) for the tests ([setup guide](docs/install-ubuntu.md)).

```bash
git clone https://github.com/Yogurt01/milk10k-skin-lesion-mlops.git
cd milk10k-skin-lesion-mlops
make up      # creates .env (random Grafana password) if missing, downloads the model package (~1.4 GB, once;
             # sha256-checked), builds the API image, starts the stack and waits until every service is healthy
curl -s localhost:8000/ready
make down    # stops it (Prometheus and Grafana data volumes are kept; `docker compose down -v` removes them)
```

| Service | URL (127.0.0.1 only) | Started by |
|---|---|---|
| API | http://localhost:8000 (`/docs` for OpenAPI) | `make up` |
| Prometheus | http://localhost:9090 | `make up` |
| Grafana | http://localhost:3000 (user `admin`, password `GRAFANA_ADMIN_PASSWORD` in `.env`) | `make up` |
| Jaeger | http://localhost:16686 | `make up` |
| nginx (optional) | http://localhost:8080 | `make up-proxy` or `make up-lb` |
| Jenkins | http://127.0.0.1:8081 | `make ci-up` |

The stack uses about 2.4 GiB of RAM. What fits together on a 16 GB laptop is in the
[memory budget](docs/memory-budget.md). If something fails, see [troubleshooting](docs/troubleshooting.md).

## Tests

```bash
make setup    # serving venv in serving/.venv with uv (Python 3.12, pinned requirements)
make test     # fast tests: unit and API, no model package needed
make lint     # ruff
```

The parity tests need six sample lesions from the MILK10k dataset, which is not in git: see
[docs/testing.md](docs/testing.md), also for the results on all 479 test lesions.

## Repository layout

```text
.
├── training/       the released model package `milk10k`: code, configs, notebooks 01–07, results, model card
├── notebooks/      notebook 08: ONNX export, model package, parity check
├── serving/        the torch-free `milk10k_serving` package, the FastAPI app, the API image and a client
├── tests/          PyTest suite for the serving code (unit, API, parity)
├── monitoring/     Prometheus scrape config and alert rules, Grafana dashboard, Jaeger configuration
├── nginx/          the optional reverse proxy's configuration
├── ci/             Jenkins in its own Compose project, configured as code
├── k8s/            Helm chart for the API, monitoring values, guide for minikube
├── deploy/         Terraform for the GKE test and its guide
├── scripts/        model download and check, smoke test, hygiene check, MLflow import, deploy helpers
├── benchmarks/     the scripts behind the serving measurements
├── docs/           architecture, guides, measurements and screenshots
├── compose.yaml    the local stack
├── Jenkinsfile     the pipeline
├── Makefile        every command in these docs (`make help`)
├── .env.example    template of `.env` (settings and the Grafana password; `.env` is never committed)
└── LICENSE         MIT for the code; data and model terms below
```

## Documentation

| Doc | What it covers |
|---|---|
| [docs/README.md](docs/README.md) | Index of every doc in reading order, and the step-by-step guides in ci/, k8s/ and deploy/ |
| [docs/architecture.md](docs/architecture.md) | Component diagram, `/predict` request path, CI/CD flow, Kubernetes layout |
| [docs/serving_measurements.md](docs/serving_measurements.md) | Memory, latency and parity measurements behind the design |

## Known limitations

- Everything is sized for one 16 GB laptop. The 3-replica cluster and its monitoring do not run together for long, and the cluster does not run next to the Compose stack and Jenkins.
- Jenkins polls GitHub every 5 minutes, because the laptop has no public URL for a webhook. It runs only when started and does not restart after a reboot.
- A failed Compose deploy is not rolled back automatically; the rollback is one manual command. The Kubernetes deploy does roll back.
- Jenkins uses the host's Docker socket, which makes it root-equivalent on the host.
- The GKE cluster is not running. It was created twice for a few hours and deleted with its project each time.
- On GKE, with 1.5 CPU and 2 threads per Pod, a prediction took about 2.0 s: twice the 1.0 s estimate.
- MLflow did not track the training runs live; their history was imported afterwards.
- The pipeline checks parity on 6 sample lesions. The full 479-lesion run needs the whole dataset and is run by hand.

## Licence

- **Code:** MIT, see [LICENSE](LICENSE).
- **MILK10k data:** [ISIC Archive MILK10k](https://challenge.isic-archive.com/data/#milk10k), CC BY-NC 4.0,
  attribution "MILK study team". The images and metadata are not included in this repository.
- **Checkpoints and model package:** derived from the MILK10k data, so they may be used and shared for
  **non-commercial purposes only**, under compatible terms. They are not stored in git.
- **Pretrained initialisation:** the `timm/resnet18.a1_in1k` weights are Apache-2.0.
