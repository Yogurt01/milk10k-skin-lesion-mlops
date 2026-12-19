# Kubernetes on a local cluster

> **Research model, not a medical device.** Its output is not a diagnosis and must not be used for clinical decisions.

The same API image and model package as the Compose stack run as 3 replicas behind one Service, on a local minikube
cluster. Prometheus and Grafana run on the same cluster from kube-prometheus-stack. Nothing leaves the machine: there
is no registry, no cloud account and no Ingress. This page summarises what ran. The step-by-step guide (create the
cluster, deploy, verify, monitoring, removal) is [k8s/README.md](../k8s/README.md).

## The API: Helm chart with 3 replicas

The Helm chart [`k8s/milk10k-api/`](../k8s/milk10k-api/) has a Deployment with `replicaCount: 3`, a ClusterIP
Service and an optional ServiceMonitor. `make k8s-deploy` installs it.

- **Model:** the image never contains the weights. Each Pod mounts the model folder from the host read-only, and an
  init container checks every file against the sha256 in `manifest.json` before the API starts.
- **Probes:** startup and readiness use `/ready`, so a Pod gets traffic only once its model is loaded. Liveness uses
  `/health`.
- **Resources:** 4 ONNX Runtime threads and 1 running prediction per Pod; memory request = limit = 2.5 GiB.
- **Security:** non-root, all capabilities dropped, read-only root filesystem.
- **Rollout:** one Pod at a time, because a fourth Pod would not fit the memory budget.

The layout is the diagram in [architecture.md §6](architecture.md#6-local-kubernetes-deployment). The reason for each
setting is in the [design table](../k8s/README.md#design-choices).

Measured with 3 replicas ([full list](../k8s/README.md#what-was-checked)):

| Check | Result |
|---|---|
| 3 Pods started together | 3/3 Ready in 10.6 s; sha256 check passed in each Pod |
| Requests spread by the Service | 30 new connections: 11 / 7 / 12 per Pod |
| Smoke test and parity | passed; max difference 2.55e-04 (tolerance 0.002) |
| One Pod deleted under traffic | 183 / 183 requests answered 200; 3/3 Ready again after 8.7 s |
| Rolling update under traffic | 373 / 373 requests answered 200 |
| Memory | about 1.9 GiB per Pod; node 6.3 GiB |

Jenkins deploys each build to the same cluster, with 1 replica, next to the Compose stack. A failed deploy is rolled
back to the last good release ([ci/README.md](../ci/README.md#the-kubernetes-stage)). The guide was also followed end
to end from a fresh clone on a new cluster.

## Monitoring on the cluster

Helm release `kps` of kube-prometheus-stack 93.10.0 is pinned by version and digest, with the values file
[k8s/monitoring/values-kube-prometheus-stack.yaml](../k8s/monitoring/values-kube-prometheus-stack.yaml). It is
installed with `make k8s-monitoring` and brings Prometheus and Grafana at the same versions as in Compose. What the
repository adds ([k8s/monitoring/](../k8s/monitoring/)):

- the API chart's ServiceMonitor, which scrapes each Pod as its own target;
- the API dashboard as a ConfigMap;
- the Compose alert rules as a PrometheusRule, generated from the same file, so the same promtool tests cover both.

Scaling the API to 0 fired `ApiDown` after about 1.5 min. It resolved when a Pod was scraped again.

3 replicas and the monitoring do not run together for long on the 16 GB laptop: the node reaches its 8 GiB cap and
the machine runs out of memory within an hour. So the 3-target screenshot and the alert drill below were taken with
Grafana stopped, and the Grafana screenshots with 2 replicas ([memory-budget.md](memory-budget.md)).

## Screenshots

| | |
|---|---|
| <a href="images/k8s-pods.png"><img src="images/k8s-pods.png" alt="kubectl get deploy,pods: deployment milk10k-api 3/3 ready, three pods running with 0 restarts on image milk10k-api:local-20e7dcf" width="240"></a> | Deployment 3/3, three Pods, 0 restarts |
| <a href="images/k8s-verify-model.png"><img src="images/k8s-verify-model.png" alt="Init container log of each of the three pods: sha256 check passed, 18 files match manifest.json" width="240"></a> | sha256 check in each Pod's init container |
| <a href="images/k8s-spread.png"><img src="images/k8s-spread.png" alt="Requests counted in each pod's log: 6, 9 and 5 of 20 new connections to the Service" width="240"></a> | 20 requests spread over the 3 Pods: 6 / 9 / 5 |
| <a href="images/k8s-describe.png"><img src="images/k8s-describe.png" alt="kubectl describe pod, filtered: restart count 0, requests and limits, startup, readiness and liveness probes, QoS class Burstable" width="240"></a> | Probes, requests and limits |
| <a href="images/helm-list.png"><img src="images/helm-list.png" alt="helm list: release milk10k-api in namespace milk10k, revision 8, deployed, chart milk10k-api-0.1.0, app version 0.1.0" width="240"></a> | Helm release `milk10k-api` |
| <a href="images/k8s-pods-ci.png"><img src="images/k8s-pods-ci.png" alt="kubectl get deploy,pods after the Jenkins deploy of build 15: deployment milk10k-api 1/1 on image milk10k-api:15-3834354, one pod running with 0 restarts" width="240"></a> | After the Jenkins deploy of build 15: 1/1 on the build's tag |
| <a href="images/jenkins-k8s-bad-tag.png"><img src="images/jenkins-k8s-bad-tag.png" alt="Jenkins drill with a wrong image tag 99-0000000: stage Kubernetes failed, Helm reports UPGRADE FAILED and rolled back to the previous release" width="240"></a> | Drill with a wrong image tag: Helm rolled back |
| <a href="images/k8s-prom-targets.png"><img src="images/k8s-prom-targets.png" alt="Prometheus target health: scrape pool serviceMonitor/milk10k/milk10k-api/0 with 3 of 3 API targets up, one per pod, job api, namespace milk10k" width="240"></a> | Prometheus on the cluster: 3 of 3 API targets, one per Pod |
| <a href="images/helm-list-monitoring.png"><img src="images/helm-list-monitoring.png" alt="helm list -A: release kps in namespace monitoring, chart kube-prometheus-stack-93.10.0, app version v0.95.2, deployed; release milk10k-api in namespace milk10k, revision 28, deployed" width="240"></a> | Helm releases `kps` and `milk10k-api` |
| <a href="images/k8s-monitoring-pods.png"><img src="images/k8s-monitoring-pods.png" alt="Pods in namespace monitoring: Grafana 3/3, Prometheus Operator, kube-state-metrics, node-exporter 1/1 and Prometheus 2/2, all running" width="240"></a> | The monitoring Pods, all running |
| <a href="images/k8s-grafana-api.png"><img src="images/k8s-grafana-api.png" alt="Grafana dashboard MILK10k: API on Kubernetes, namespace milk10k, last 15 minutes: request rate, requests per pod, latency, inference time, 2 API targets up, CPU and memory per pod against the limit" width="240"></a> | Grafana "MILK10k: API on Kubernetes", 2 replicas |
| <a href="images/k8s-grafana-pods.png"><img src="images/k8s-grafana-pods.png" alt="Grafana default dashboard Kubernetes / Compute Resources / Namespace (Pods) for milk10k: CPU and memory of the API pods against requests and limits, about 2 GiB per pod" width="240"></a> | Grafana default dashboard: Pod CPU and memory against requests and limits |
| <a href="images/k8s-alert-firing.png"><img src="images/k8s-alert-firing.png" alt="Prometheus alerts page, rule group milk10k-api: ApiDown firing with labels job api and severity critical after the API was scaled to 0; the other three rules inactive" width="240"></a> | `ApiDown` firing after the API was scaled to 0 |

Click a screenshot for the full size. The 3-replica screenshots come from a later deployment of the same release,
by hand.
