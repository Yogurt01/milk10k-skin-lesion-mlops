# Memory budget: what runs together

> **Research model, not a medical device.** Its output is not a diagnosis and must not be used for clinical decisions.

Everything was run on one laptop: 16 GB RAM (14 GiB usable), 16 CPU threads ([install-ubuntu.md](install-ubuntu.md)
has the reference machine). The desktop with a browser and an editor was open, so "host available" is what was left
for the project. Memory is from `docker stats` unless a row says otherwise. "Host available" is `free` on the host at
the same time.

| Configuration | Memory of the project | Host available | Runs together? | Source |
|---|---|---|---|---|
| Compose: API alone (1 container, limit 3 GiB) | 1.80 GiB idle; 2.15 GiB under 2 parallel requests | n/a | part of the stack below | [measurements §10](serving_measurements.md#10-monitoring-stack-metrics-dashboards-traces) |
| Compose: API + Prometheus, Grafana, cAdvisor, node-exporter, Jaeger | 2.16 GiB idle, 2.47 GiB under 2 parallel requests | 6.0 GiB idle, 5.7 GiB under load | yes: the whole stack fits next to the desktop | [measurements §10](serving_measurements.md#10-monitoring-stack-metrics-dashboards-traces) |
| Compose stack + nginx (profile `proxy`) | nginx 4.7 MiB idle, at most 16.8 MiB under 2 parallel requests through nginx; peak 83.5 MiB of its 128 MiB limit with three 21 MiB uploads at once (63.0 MiB of it the upload temp files); the 7 containers 2.74 GiB idle, 2.75 GiB under load (API 2.25 GiB after the upload tests) | 6.4 GiB idle, 6.3 GiB under load | yes | measurement notes |
| Compose stack + nginx + a second API replica (profile `lb`) | 4.53 GiB idle (APIs 2.01 and 2.03 GiB, nginx 14.6 MiB); at most 4.86 GiB under 2 parallel requests through nginx (APIs 2.18 and 2.19 GiB) | 4.9 GiB idle, at least 4.6 GiB under load | yes, without Jenkins (not measured with it) | measurement notes |
| Jenkins alone (limit 2 GiB, swap 0) | 541 MiB idle; 1,300 MiB peak during a build (1,141 MiB anonymous); 419 to 431 MiB idle right after a start | 8.7 to 8.8 GiB idle right after a start | yes, alone or with Compose (next row) | measurement notes |
| Compose stack + Jenkins | 563 MiB for Jenkins idle with the stack up; idle after a pipeline build: the stack's 6 containers 2.40 to 2.41 GiB (API 2.01 GiB) and Jenkins 830 to 847 MiB | 5.4 GiB idle; at least 5.36 GiB during a build; 6.2 to 6.3 GiB idle after a build | yes, on this machine, with other applications closed | measurement notes |
| minikube, 1 API replica (node container capped at 8 GiB) | 2.65 GiB | 9.3 GiB | alone; Compose and Jenkins stopped | guide run from a fresh clone |
| minikube, 1 replica + Prometheus and Grafana (Helm) | 3.73 to 3.86 GiB | 8.2 to 8.3 GiB | alone; the supported monitoring run | guide run from a fresh clone |
| minikube, 3 API replicas | 6.34 GiB (5.12 GiB peak during the deployment) | 5.5 GiB | alone; Compose and Jenkins stopped | guide run from a fresh clone |
| minikube, 3 replicas + monitoring | does not fit: memory ran out, swap rose to 3.9 of 4.0 GiB and the kernel killed the small monitoring Pods | 1.2 GiB | no | measurement notes |
| minikube + Compose + Jenkins | does not fit: swap reached 2.9 GiB in one pipeline run | n/a | no | measurement notes |

"Measurement notes" and "guide run" rows come from the author's own measurement records, kept outside this
repository. The guides do not repeat these numbers.

What this means:

- Compose and Jenkins can run together.
- The Kubernetes cluster runs on its own: stop Compose and Jenkins first, and run `make k8s-stop` when done.
- On the cluster, use 1 replica when the monitoring is installed, and 3 replicas only without it
  ([kubernetes.md](kubernetes.md)).
- The GKE runs use the cloud's memory, not the laptop's ([cloud-gke.md](cloud-gke.md)).

Per-process memory of the model (RSS, swap, container limits) is in
[serving_measurements.md](serving_measurements.md#9-container-image-compose-model-fetch).
