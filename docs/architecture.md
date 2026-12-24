# Architecture

> **Research model, not a medical device.** Its output is not a diagnosis and must not be used for clinical decisions.

The API, its model package and the monitoring stack run with one command (`make up`). A local Jenkins, configured as
code, runs the pipeline test → build → deploy → smoke → parity → Kubernetes on every push to `main`, and Prometheus
has 4 alert rules. The API also runs as 3 replicas on a local minikube cluster
from a Helm chart (section 6, `make k8s-deploy`), and the pipeline deploys each build's image there (1 replica next to
the Compose stack). Prometheus and Grafana run on that cluster from a pinned Helm chart (kube-prometheus-stack) and
scrape each API Pod. This was checked with 1, 2 and 3 API replicas; 3 replicas and monitoring together exceed the
16 GB laptop, so they ran together only briefly, with Grafana stopped.

The cloud part ran twice and was destroyed each time ([cloud-gke.md](cloud-gke.md)). The first run was by hand from
the laptop: Terraform created a zonal GKE cluster, a registry and a private bucket; the same chart ran 3 replicas with
the model copied from the bucket through Workload Identity; kube-prometheus-stack scraped them. The second run went
through the pipeline. Its opt-in stage `GKE deploy` (build parameter `DEPLOY_GKE`, off for every normal build) waited
for an approval, then pushed the build's image to Artifact Registry and upgraded the chart on GKE. It used a 1-hour
access token of a CI service account, minted at the prompt (no key file), and passed smoke and parity on a GKE Pod.

An optional nginx reverse proxy (official image) runs in two Compose profiles next to the published API: `proxy`
(`make up-proxy`) and `lb` (`make up-lb`, a second API replica). It adds edge limits (body size, timeouts, a rate limit
on `/predict`) and an HTTP cache for `GET /openapi.json` only; the default stack is unchanged. The diagrams are derived
from the code and are updated whenever a part is added.

Every part shown in the diagrams is implemented; nothing planned is drawn. In the component and Kubernetes diagrams
(sections 1 and 6) a dashed frame groups the parts that run in one place, and the one dashed arrow (ServiceMonitor to
API Pods) is a selection, not traffic. In the sequence diagrams of sections 2 to 4 a dashed arrow is a reply.

## 1. Components

[![Component diagram: Serving · Docker Compose with nginx, API replica 2, the model package on the host and the API container (FastAPI app, /metrics endpoint, OpenTelemetry SDK, Predictor, ONNX Runtime); Observability · Docker Compose with Prometheus, Grafana, Jaeger, node-exporter and cAdvisor; the API client, the GitHub Release, the ML engineer, the browser and the host](diagrams/components-runtime.svg)](images/components-runtime.png)

Details not shown in the diagram:

- The client calls the API on 127.0.0.1:8000 (`make up` or `make serve`) or through nginx on 127.0.0.1:8080
  (`make up-proxy` or `make up-lb`). The example client is `serving/client.py`.
- nginx 1.30 runs only in the Compose profiles `proxy` and `lb`. It sets limits, rate-limits requests and caches
  `GET /openapi.json` only. It reaches `api:8000` through Docker's DNS and resolves the name again every 10 s.
- API replica 2 is the Compose service `api-2` in profile `lb`. It shares the DNS alias `api`, which is how nginx
  reaches both replicas.
- The API container is the Compose service `api`. The FastAPI app (`api.py`) sets a request id and limits concurrent
  predictions. Metrics come from `metrics.py`; `tracing.py` records a server span plus the stage spans.
- The model package (15 ONNX files and `manifest.json` with the sha256 of each) is not in the image. It is
  bind-mounted read-only at `/models`, verified against the manifest and loaded once at startup.
- The GitHub Release is `model-v1.0.0`. `scripts/fetch_model.sh` downloads its assets with curl and checks the sha256
  of each file.
- The monitoring services share the internal Compose network `monitoring`. Versions: Prometheus v3.16 (with the alert
  rules), Grafana 13.3 (provisioned datasource and dashboard), node-exporter v1.12, cAdvisor v0.60 (per container, plus
  the host network), Jaeger v2.23 (in memory).
- Prometheus scrapes the API's `/metrics` every 15 s and finds `api:8000` through DNS. Grafana's datasource is
  `prometheus:9090`. Traces go over OTLP/HTTP to `jaeger:4318` in batches; a down Jaeger does not fail a request.
- The host mounts are `/proc`, `/sys` and `/`, all read-only, plus the Docker and containerd sockets.
- The browser runs on the same machine and opens 127.0.0.1:9090 (Prometheus), :3000 (Grafana) and :16686 (Jaeger).

[![Component diagram: the developer; CI/CD and infrastructure as code (GitHub repository, Jenkins, Terraform); the host machine (Docker Compose stack, model package on the host); Local Kubernetes · minikube (Helm chart, kube-prometheus-stack); Google Cloud · short-lived test setup (Artifact Registry, Cloud Storage bucket, GKE cluster, kube-prometheus-stack on GKE)](diagrams/components-delivery.svg)](images/components-delivery.png)

Details not shown in the diagram:

- Jenkins 2.580.2 LTS runs in Compose, configured with JCasC and Job DSL. It builds the image and runs
  `compose up` through the host's Docker socket; the Compose deploy uses the local image `milk10k-api:build-sha7`.
- The GKE deploy is an opt-in Jenkins stage. Its `helm upgrade` uses a 1-hour CI token. By hand, the image is pushed
  with `make gke-push`. Artifact Registry has immutable tags, and the GKE nodes pull with their node identity.
- On minikube the chart is `k8s/milk10k-api`, deployed by hand with `make k8s-deploy`.
- kube-prometheus-stack is chart 93.10, installed with Helm.
- Terraform keeps its state locally and creates the GKE cluster, the bucket and the registry; `make gke-down` removes
  them.
- The cluster is GKE Standard, zonal, with 2 nodes. The model goes into the private bucket with
  `make gke-model-upload`; each Pod's init container copies it through Workload Identity.

| Component | Status | Evidence |
|---|---|---|
| Client | external; example client implemented | Any HTTP client; [`serving/client.py`](../serving/client.py) (standard library only) |
| FastAPI app (`/health`, `/ready`, `/predict`) | implemented | [`serving/src/milk10k_serving/api.py`](../serving/src/milk10k_serving/api.py); request ids and access log; started with `make serve` ([Makefile](../Makefile)) |
| Predictor (decode, preprocessing, assembly) | implemented | [`predictor.py`](../serving/src/milk10k_serving/predictor.py), [`preprocess.py`](../serving/src/milk10k_serving/preprocess.py); cap on decoded image pixels |
| ONNX Runtime, 15 member sessions | implemented | [`package.py`](../serving/src/milk10k_serving/package.py) (`load_package`, `Ensemble`) |
| Model package with sha256 manifest | implemented | Built by [notebook 08](../notebooks/08_export_for_deployment.ipynb) ; verified at startup by `verify_package`. Not in git and not in the image: mounted read-only into the container |
| GitHub Release `model-v1.0.0` | implemented | 19 assets; [`scripts/fetch_model.sh`](../scripts/fetch_model.sh) (`make fetch-model`) downloads them without a token, pins the manifest's sha256 and checks every file |
| `/metrics` (API and model metrics) | implemented | [`metrics.py`](../serving/src/milk10k_serving/metrics.py): requests by route template / method / status, latency histogram, running and waiting predictions, 503-busy counter, model ready / load time / info, stage durations, P(malignant) histogram; labels bounded (unmatched paths → `unmatched`) |
| Prometheus, node-exporter, cAdvisor | implemented | [`monitoring/prometheus/`](../monitoring/prometheus/) (scrape config, 4 alert rules with promtool unit tests in `alert-rules.test.yml`: ApiDown incl. a missing target, ApiModelNotReady, ApiHighErrorRate, ApiHighLatencyP95); all 4 targets up. node-exporter and cAdvisor only on the internal network, host folders read-only; cAdvisor also reads the Docker and containerd sockets to name containers, which gives it control over Docker (accepted for a local stack) |
| Grafana (machine resources and API dashboard) | implemented; dashboard checked by eye | [`monitoring/grafana/`](../monitoring/grafana/): provisioned datasource and one dashboard (host, containers, API rows; every panel query returns data through the Prometheus API). Admin password only from `.env`; analytics and update checks off |
| Jaeger v2 via the OTLP exporter | implemented; UI and span tags checked by eye | [`tracing.py`](../serving/src/milk10k_serving/tracing.py): OTLP/HTTP to `jaeger:4318` when `OTEL_EXPORTER_OTLP_ENDPOINT` is set, FastAPI instrumentation (probes and `/metrics` excluded), stage spans; [`monitoring/jaeger/config.yaml`](../monitoring/jaeger/config.yaml) (in-memory, 10,000 traces) |
| nginx (reverse proxy, load balancing in a Compose profile, GET-only cache exercise) | implemented, optional (Compose profiles `proxy` and `lb`) | [`nginx/nginx.conf`](../nginx/nginx.conf) and the `nginx` and `api-2` services in [`compose.yaml`](../compose.yaml); `make up-proxy` / `make up-lb`. Official `nginx:1.30.9-alpine-slim` by digest, run as uid 101 with no capabilities, 127.0.0.1:8080, 128 MiB limit including a 64 MiB tmpfs for upload temp files and the cache. Body limit 21 MiB (the API's own), timeouts 5 s / 60 s, `/predict` limited to 10 requests/s per client (burst 20, then 429 with Retry-After), nginx's own errors as JSON, `/metrics` not proxied, `X-Request-ID` passed through or set. Cache on `GET /openapi.json` only (1 min, `X-Cache-Status`); `/predict` is never cached. Uploads are buffered in the tmpfs, never on disk; about 3 maximum-size uploads fit in flight (more get a JSON 500), real uploads are far smaller. Profile `lb`: `api-2` shares the DNS name `api`, nginx resolves it through Docker's DNS at request time, so requests reach both replicas (not in strict alternation); Prometheus scrapes both. Never the retired community Ingress NGINX on Kubernetes |
| GitHub repository | implemented | Public repository |
| Jenkins in Compose | implemented | [`ci/`](../ci/README.md): `jenkins/jenkins:2.580.2-lts-jdk21` by digest + Docker CLI, Buildx, Compose, make, uv; 69 pinned plugins; JCasC + Job DSL (no setup wizard, no anonymous access, UI on 127.0.0.1:8081); host Docker socket (root-equivalent, documented); `make ci-up` / `make ci-down`. [`Jenkinsfile`](../Jenkinsfile): section 3 |
| Image registry | implemented for the two GKE tests, then destroyed; used by the pipeline only in its opt-in stage `GKE deploy` | Artifact Registry repository created by Terraform (immutable tags). By hand: `make gke-push` through gcloud's credential helper. From Jenkins: `scripts/gke_ci.sh push` with `docker login --password-stdin` and the CI service account's 1-hour token, in a temporary Docker config. Normal builds need no registry: they tag `milk10k-api:<build>-<sha7>` locally and keep the newest 3 |
| API image | implemented | [`serving/Dockerfile`](../serving/Dockerfile): pinned `python:3.12.16-slim-trixie` (tag + digest), pinned requirements then the package with its `api` extra, no torch, uid 10001, healthcheck on `/ready` with the Python standard library, uvicorn without `--workers` |
| Docker Compose stack | implemented (api + 5 monitoring services; nginx and a second API replica in optional profiles) | [`compose.yaml`](../compose.yaml), `make up` / `make down`: images pinned by tag + digest, model mounted read-only, UIs on 127.0.0.1 only, internal network `monitoring` for scrapes and OTLP, every service `cap_drop: ALL` + `no-new-privileges` + a memory limit without swap + json-file log rotation (10 MB × 3), Jaeger's `/tmp` on a tmpfs (no anonymous volume per recreate), Prometheus starts with the API without waiting for its health, so an API that cannot load its model still shows up in monitoring (`milk10k_model_ready` 0); Grafana waits for a healthy Prometheus; checked with one command from a fresh clone |
| Compose deploy by the pipeline | implemented | Deploy stage: `docker compose up -d --no-build --wait` with `API_IMAGE_TAG`, model from the CI copy (read-only), Grafana password from a Jenkins credential; then smoke test and HTTP parity against `http://api:8000`. No automatic rollback: a failed deploy is rolled back by hand ([ci/README.md](../ci/README.md)) |
| minikube with a Helm chart, 3 replicas | implemented; checked with 3 replicas | [`k8s/`](../k8s/README.md): Helm chart `milk10k-api` (Deployment + ClusterIP Service, `replicaCount: 3`, a ServiceMonitor when the cluster has the CRD), local values, namespace; image loaded into the node with a pinned tag; model from the host folder, read-only, sha256-checked by an init container; section 6. The pipeline's Kubernetes stage deploys each build with [`scripts/k8s_deploy.sh`](../scripts/k8s_deploy.sh) (1 replica, rollback on failure; [ci/README.md](../ci/README.md#the-kubernetes-stage)) |
| kube-prometheus-stack via Helm, local cluster | implemented; checked with 1, 2 and 3 API replicas (3 only briefly, Grafana stopped: memory) | [`k8s/monitoring/`](../k8s/monitoring/): chart 93.10.0 pinned by OCI digest, values file with only the changed keys (no Alertmanager, no control-plane scrapes minikube cannot serve, 1 day retention, memory limits), Grafana login from a gitignored file via a Secret, UIs by port-forward on 127.0.0.1; the API chart's ServiceMonitor (one target per Pod, job `api`), the API dashboard as a ConfigMap, the 4 alert rules as a PrometheusRule generated from `alert-rules.yml`; section 6 |
| kube-prometheus-stack on GKE | implemented; run once, in the first GKE test, then destroyed | The same pinned chart and values file plus [`values-kps-gke.yaml`](../k8s/monitoring/values-kps-gke.yaml) (kube-dns instead of CoreDNS); `make gke-monitoring`; every target up (api 3, kubelet 6, node-exporter 2); screenshots in [cloud-gke.md](cloud-gke.md#screenshots) |
| Terraform, GKE, GCS copy of the package | implemented; run twice (the second time with the Jenkins stage), each time torn down the same day and the project deleted | [`deploy/terraform/`](../deploy/terraform/) (17 resources, local state), [`scripts/gke.sh`](../scripts/gke.sh) behind `make tf-*` / `gke-*`; zonal Standard cluster, 2 × e2-standard-4; private bucket read by an init container through Workload Identity (no key file, no mounted token); `make gke-down` + leftover check by project; runbook and measured results in [deploy/README.md](../deploy/README.md) |

## 2. `POST /predict` request path

Derived from [`api.py`](../serving/src/milk10k_serving/api.py). The status codes and the steps that raise them are
listed in that file's docstring and in the OpenAPI `responses`. Form parsing and field validation run inside FastAPI,
before the body of the `predict` handler. `predict` is an `async def` that waits for a slot of the
`PredictionLimiter` in the event loop (a waiting request holds no thread), then runs the blocking work in the
threadpool, so at most `MAX_CONCURRENT_PREDICTIONS` threads do inference. `/health`, `/ready` and
`get_predictor` are `async def` and never wait for the threadpool.

[![Sequence diagram: steps 1 to 31 of a POST /predict request, between Client, uvicorn / FastAPI, get_predictor, PredictionLimiter, read_limited, metadata_errors, Predictor, to_response, the model-loader thread and Jaeger (OTLP)](diagrams/predict-request-path.svg)](images/predict-request-path.png)

Each flow in sections 2 to 4 also has an interactive version in docs/diagrams/
([predict-request-path.html](diagrams/predict-request-path.html), [cicd-flow.html](diagrams/cicd-flow.html),
[ci-network.html](diagrams/ci-network.html)): download the file and open it in a browser, then click a step or use the
left and right arrow keys (Esc shows all steps).

Details not shown in the diagram:

- At startup the lifespan hook calls `ModelState.start()`. `verify_package` checks the size and sha256 of every file
  listed in the manifest.
- After a successful load the OpenAPI schema is rebuilt with the package vocabulary. After a failed load the error has
  its absolute paths redacted; the full detail is only in the server log.
- nginx listens on 127.0.0.1:8080 and answers its 413 and 429 itself. It reads the whole request body first, and closes
  the API connection when its own client leaves.
- The request id comes from the `request_context` middleware; the 413 in step 9 comes from the `limit_request_size`
  middleware.
- `derm_image`, `sex` and `fitzpatrick_type` are required; `age_approx` must be 0-120.
- The wait for a slot runs in the event loop. "Full" means `MAX_CONCURRENT_PREDICTIONS` predictions running and
  `MAX_QUEUED_PREDICTIONS` waiting. A busy 503 adds 1 to the busy counter, and `/ready` stays 200. A queued request
  also gets a slot when one frees up while it waits.
- A listener for `http.disconnect` notices a client that leaves while queued. Its slot is released at once and no
  prediction runs; nobody receives the 499.
- `clinical_image` is read only when it was sent. Steps 21 and 23 run in one span, `validate_input`. "site" is
  `anatomical_site_general`; the vocabulary is the package's `tabular_encoding.json`.
- An omitted age or site is encoded as missing (step 25). Step 26 records one `ensemble_member` span per ONNX Runtime
  session and the stage-duration metrics.
- The 422 in step 27 covers a dermoscopic image that is missing or not decodable, and either image above
  `OPENCV_IO_MAX_IMAGE_PIXELS`.
- `to_response` also receives `metadata_missing` (step 29). The 200 response always carries the disclaimer.
- Finished spans are batched in a background thread; a down Jaeger costs a log line, never the request (step 31).
- The access log line holds the request id, path, status, latency and size. Every response is counted in
  `milk10k_http_requests_total` and in the latency histogram, by route template. Any other exception gets a 500 with a
  generic message; the traceback and request id are only in the server log.

`GET /health` always returns 200. `GET /ready` returns 503 while loading or after a failed load, and 200 when ready,
also under overload. `GET /metrics` returns the Prometheus text format. All three are `async def`, so they answer while
every prediction slot is busy, and none of them creates a trace. In the container the
same path runs unchanged; the Docker healthcheck polls `/ready` on the container port, so a failed load shows as
`unhealthy` (the process keeps running; Docker restarts it only when it exits).

## 3. CI/CD and deployment flow

[![Sequence diagram: CI/CD steps 1 to 17 and the by-hand steps H1 and H2, between Developer, GitHub, Jenkins, the host Docker and Compose stack, minikube, admin (approval), and GKE and Artifact Registry](diagrams/cicd-flow.svg)](images/cicd-flow.png)

Unit tests, lint and hygiene run as parallel stages, then the Terraform checks; any failure skips every later stage, and the `post`
block still detaches the network and deletes the sample images. Each stage has its own timeout; one executor, no
concurrent builds. The main path ends with parity against the deployed image. After it come the Kubernetes stage
(local cluster, no registry: the image is copied into the node) and the opt-in GKE stage. The GKE stage ran once for
real (build #22: approval, push, deploy, smoke and parity; the build ended UNSTABLE because the Kubernetes stage found
minikube stopped on purpose). The approval wait holds the only executor for at most 15 minutes. Measured serving cost,
which sizes the replicas and limits, is in [serving_measurements.md](serving_measurements.md).

## 4. CI network and Docker access

[![Sequence diagram: steps 1 to 8 between the Jenkins container (network milk10k-ci_default), the host Docker daemon (/var/run/docker.sock), the stack network milk10k_default and api:8000 (milk10k-api:build-sha7)](diagrams/ci-network.svg)](images/ci-network.png)

Jenkins talks to the host's Docker daemon through the mounted socket, which is root-equivalent on the host (a `:ro`
mount does not change that; tested). JENKINS_HOME is mounted at the same absolute path inside and outside the
container because the daemon resolves Compose bind mounts on the host. Jenkins joins the stack network only while a
build needs `http://api:8000` and leaves it in `post { always }`; the stack's own `make down` therefore removes the
network cleanly.

## 5. CI design choices

| Topic | Choice | Reason |
|---|---|---|
| Docker access | Host socket; non-root Jenkins with the socket's group, no capabilities, UI on 127.0.0.1, `main` only | Jenkins must build images and run Compose on this machine; Docker-in-Docker is privileged too and would deploy a nested copy, not the stack the README shows |
| JENKINS_HOME | `~/milk10k-ci/jenkins_home`, same absolute path inside and outside | The host daemon resolves Compose bind mounts, so workspace paths must exist on the host |
| Image destination | No registry for normal builds; local tag `<build>-<sha7>`. The opt-in GKE stage pushes that tag to Artifact Registry | Build and deploy run on the same machine: no credentials, nothing leaves the laptop; only a build started with `DEPLOY_GKE=true` and approved pushes, with a 1-hour token |
| Model in CI | Read-only hard-linked copy, checked with `fetch_model.sh --check`, never downloaded | The download takes minutes; the check takes about a second |
| Dataset | Read-only mount at its host path, only for `make_sample.py --data-dir` | The sample lesions are dataset images and may not be stored in git |
| Parity | HTTP parity against the deployed API; the 479-lesion test deselected | Proves the image that actually serves; the full run needs the whole dataset |
| Failed deploy | Manual rollback (documented limitation) | Keeps the pipeline simple; the newest 3 image tags stay available |
| Resources | 2 GiB without extra swap, `-Xmx768m`, 1 executor, started on demand | Measured peak about 1.3 GiB; a 16 GB laptop also runs the stack |
| Tests | Inside the Jenkins container with uv and the Makefile; uv cache under JENKINS_HOME | The same commands as on a developer machine; dependencies downloaded once |
| Jenkins image | 2.580.2 LTS on JDK 21 by digest; kubectl v1.37.2 and Helm v4.3.2 with pinned sha256 | Current LTS; kubectl within one minor version of the cluster, Helm as on the host |
| Cluster credentials | ServiceAccount with a Role in namespace `milk10k` only (the chart's Deployment, Service and ServiceMonitor); 30-day token in a gitignored kubeconfig, loaded as a Jenkins file credential, bound only in the Kubernetes stage | Least privilege for the pipeline's kubectl and Helm, and the same shape a cloud cluster needs; the Docker socket still makes Jenkins root-equivalent on the host |
| Cluster network | Attach to the cluster's Docker network during the stage, detach in `post` | Works whether or not the cluster exists; Docker isolates the networks otherwise |
| Image into the cluster | `docker save` piped into containerd in the node (`ctr images import`) | No registry and no minikube files inside Jenkins; becomes a `docker push` with a registry |
| Replicas in CI | 1 replica, `maxSurge: 1`, `maxUnavailable: 0` | 3 replicas do not fit next to the Compose stack and Jenkins on 16 GB; the old Pod serves until the new one is ready |
| Failed Kubernetes deploy | `helm upgrade --rollback-on-failure`, 5 min | The last good release keeps serving (checked with a wrong image tag) |
| Cluster not running | Stage and build UNSTABLE with a message | Not red for a stopped laptop cluster, never silently green |
| Configuration | JCasC + Job DSL, setup wizard off, plugins pinned | Jenkins is recreated from the repository alone |
| Secrets | Gitignored `ci/secrets/` files as Compose secrets, loaded by JCasC | No credentials in git or in the image |
| Network | Attach to the stack network at deploy, detach in `post { always }` | Jenkins can start before the stack exists, and `make down` removes the network cleanly |
| Image tag | `image: milk10k-api:${API_IMAGE_TAG:-dev}` in `compose.yaml` | A plain `make up` keeps building `dev`; the pipeline deploys its own tag |
| Failure drill | Through Jenkins Replay | The failure path is tested without a broken commit in the history |
| Python versions | CI tests on CPython 3.12.14, the image on 3.12.16 | Parity runs against the image, so it tests the Python that serves |

## 6. Local Kubernetes deployment

[![Kubernetes diagram: the host machine (kubectl port-forward, Developer or Jenkins deploy script, model package folder) and the minikube node with the API image, the model folder, kubelet, a kubectl exec test client, and Namespace milk10k · Helm release milk10k-api with Service milk10k-api and a Deployment of 3 replicas (Pod 1 to Pod 3)](diagrams/k8s-local.svg)](images/k8s-local.png)

Details not shown in the diagram:

- The deploy script is `scripts/k8s_deploy.sh`, run from the developer machine or by the Jenkins Kubernetes stage.
  The image `milk10k-api` has a pinned tag and is never pulled.
- The minikube profile is `milk10k`, with the docker driver, capped at 8 GiB.
- The startup probe also uses `GET /ready`.
- The Service is a ClusterIP on port 8000. The test client opens a new connection for each request, so kube-proxy
  spreads the requests over the Pods.
- The init container is `verify-model`; the API container runs 4 inference threads.

How to run and check it: [k8s/README.md](../k8s/README.md). Measured with 3 replicas:

- **Pod start:** the init container checks every package file against `manifest.json`; then the API loads the 15
  ONNX sessions while `/ready` answers 503, and the startup probe keeps the Pod out of the Service until it is 200.
  3 Pods started together: 3/3 Ready in 10.6 s (sha256 check about 3 s, model load 3.3–3.4 s).
- **Traffic:** the Service spreads new connections over the Ready Pods (30 requests: 11 / 7 / 12).
  `kubectl port-forward` is pinned to one Pod, so it is used only for the smoke and parity tests (parity 2.55e-04,
  tolerance 0.002).
- **Rollout:** one Pod at a time (`maxSurge: 0`, `maxUnavailable: 1`), because a 4th Pod would not fit the memory
  budget. Terminating Pods are not counted, so an old Pod can briefly overlap with its replacement (4 Pods were seen).
  Each old Pod waits 5 s (`preStop` sleep) before it stops, as a precaution; rollouts without it were not tested.
  No failed request out of 373 during a rollout, 183 out of 183 while a Pod was deleted and replaced (Ready again
  after 8.7 s).
- **Resources and security:** see the design table in [k8s/README.md](../k8s/README.md#design-choices) and the
  measurements in [serving_measurements.md](serving_measurements.md).

### Monitoring on the local cluster

[![Kubernetes diagram: the host machine (API deploy, browser, password file, the developer running make k8s-monitoring) and the minikube node with Namespace monitoring · kube-prometheus-stack (Prometheus Operator, Prometheus, Grafana, node-exporter, kube-state-metrics, Secret grafana-admin, Dashboard ConfigMap, PrometheusRule), Namespace milk10k (ServiceMonitor, API Pods) and kubelet + cAdvisor](diagrams/k8s-monitoring.svg)](images/k8s-monitoring.png)

Details not shown in the diagram:

- `make k8s-monitoring` installs chart 93.10.0, pinned by digest, as the Helm release `kps`, then runs
  `kubectl apply -k k8s/monitoring` for the alert rules and the dashboard.
- The password file is `k8s/secrets/grafana-admin-password`; `make k8s-grafana-secret` pipes it into the Secret.
- The browser reaches Prometheus on 127.0.0.1:19090 and Grafana on 127.0.0.1:13000.
- The API is deployed by hand or from Jenkins; `values-local.yaml` turns its ServiceMonitor on.
- The Prometheus Operator provides the ServiceMonitor and PrometheusRule CRDs and reads only objects labelled
  `release=kps`.
- Prometheus is v3.16 and evaluates the rules every 15 s. Grafana is 13.3; its datasource has the uid `prometheus`.
- Object names: PrometheusRule `milk10k-api`, ConfigMap `milk10k-api-dashboard` with the label
  `grafana_dashboard=1`, ServiceMonitor `milk10k-api` (port `http`, job `api`). The ServiceMonitor selects the
  Service's endpoints; the API Pods serve `/metrics` on port 8000.

- **One target per replica:** the ServiceMonitor points Prometheus at the Service's endpoints, so each API Pod is
  scraped on its own address (labels `namespace`, `pod`), not through the load-balanced ClusterIP.
- **Same rules as Compose:** the PrometheusRule is generated from `monitoring/prometheus/alert-rules.yml` and the job
  is named `api`, so the promtool tests cover both. Scaling the API to 0 fired ApiDown (no target at all) after
  about 1.5 min; it resolved when a Pod was scraped again.
- **Footprint:** the monitoring Pods use about 0.6 GiB together, 1.0–1.7 GiB in the node; no Alertmanager. With 3
  API replicas the 8 GiB node is at its cap and the laptop runs out of memory within an hour (the kernel killed
  Prometheus and other monitoring processes; the API Pods survived), so monitoring normally runs next to 1 or 2
  replicas.
- **Removal:** Helm keeps the operator's CRDs; take the ServiceMonitor out of the API release before deleting them
  (order in [k8s/README.md](../k8s/README.md#6-stop-or-remove)).
