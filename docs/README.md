# Documentation

> **Research model, not a medical device.** Its output is not a diagnosis and must not be used for clinical decisions.

The root [README](../README.md) is the short version. These pages hold the detail, one topic per file, in the order a
new reader would want them. Each page describes what was built and run, and the screenshots that show it. The
step-by-step guides stay next to their code, in the component folders listed below.

## Start here

| Doc | What it covers |
|---|---|
| [architecture.md](architecture.md) | Every component and how they connect; the `POST /predict` request path; the CI/CD flow; the Kubernetes layout |
| [install-ubuntu.md](install-ubuntu.md) | Base tools, Docker Engine, uv and Python 3.12 on Ubuntu; the reference machine every number comes from |
| [compose-stack.md](compose-stack.md) | `make up` in detail: the services, the optional nginx profiles, model download, settings |
| [memory-budget.md](memory-budget.md) | What fits together on a 16 GB laptop: Compose, Jenkins, minikube |
| [troubleshooting.md](troubleshooting.md) | Ports in use, Docker permissions, unhealthy containers, memory and disk |

## Parts of the system

| Doc | What it covers |
|---|---|
| [model.md](model.md) | The model, the notebooks from data to deployment, the run history in MLflow |
| [api.md](api.md) | Endpoints, examples, form fields, status codes, overload, tracing, request ids |
| [monitoring.md](monitoring.md) | Prometheus targets and alert rules, the Grafana dashboard, Jaeger traces |
| [testing.md](testing.md) | Unit and API tests, parity tests, the run on all 479 test lesions |
| [ci-cd.md](ci-cd.md) | The Jenkins pipeline: stages, the Kubernetes stage, the daily build, the opt-in GKE stage |
| [kubernetes.md](kubernetes.md) | 3 replicas on minikube with Helm, and Prometheus and Grafana on the cluster |
| [cloud-gke.md](cloud-gke.md) | The two GKE runs with Terraform: what ran, cost, teardown |

## Measurements

| Doc | What it covers |
|---|---|
| [serving_measurements.md](serving_measurements.md) | Model size, memory, latency, CPU parity, smaller variants, ONNX export, concurrency, container and monitoring stack |
| [parity_full.md](parity_full.md) | All 479 test lesions through the API, on the host and in the container |

## Guides next to the code

| Folder | Guide |
|---|---|
| [ci/](../ci/README.md) | Set up and run Jenkins, the pipeline stages, security notes, pitfalls |
| [k8s/](../k8s/README.md) | Create the minikube cluster, deploy, verify, install monitoring, remove |
| [deploy/](../deploy/README.md) | The GKE runbook: costs, quotas, every step, measured results, teardown |
| [monitoring/](../monitoring/README.md) | The Prometheus, Grafana and Jaeger configuration files |
| [serving/](../serving/README.md) · [tests/](../tests/README.md) · [scripts/](../scripts/README.md) | The serving package, the test suite, the helper scripts |
| [training/](../training/README.md) | The released model package: training code, notebooks, results, [model card](../training/MODEL_CARD.md) |

Screenshots are in [images/](images/), and each one is shown in the doc of the part it belongs to.
