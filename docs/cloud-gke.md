# Cloud: GKE with Terraform

> **Research model, not a medical device.** Model weights: CC BY-NC 4.0, MILK study team, non-commercial use only.
> They were never in the image or in git; during each test they sat in a private bucket that was deleted with the rest.

The same Helm chart as on minikube ran on a short-lived Google Kubernetes Engine cluster, twice. Each time it was
created with Terraform, run for a few hours, then torn down, and the project was deleted. Nothing runs in the cloud
now. This page summarises the two runs. The runbook (costs, quotas, every step, teardown and the measured details)
is [deploy/README.md](../deploy/README.md).

## What Terraform creates

The code in [deploy/terraform/](../deploy/terraform/) keeps its state locally and creates:

- the needed APIs;
- an Artifact Registry repository with immutable tags;
- a private Cloud Storage bucket for the model package;
- service accounts for the nodes and for CI, with no key file;
- a zonal Standard cluster with 2 × e2-standard-4 nodes;
- a budget alert.

The Pods copy the model from the bucket through Workload Identity, and every Pod checks it by sha256 before the API
starts. The API and the control plane are not open to the internet. The outside check used a load balancer limited to
one address, removed right after. The reasons for each choice are in the
[design table](../deploy/README.md#design-choices).

Jenkins checks the Terraform code (format, validate, tflint) on every build, without a plan or a credential
([ci/README.md](../ci/README.md#the-pipeline)).

## First run: by hand

| What | Result |
|---|---|
| Plan, apply | 17 resources; apply 9 min 48 s; a second plan showed no changes |
| API | 3/3 Ready in 108 s; the model copied from the bucket in 46 s per Pod; each Pod passed its sha256 check |
| Tests | smoke passed; parity on the sample lesions, max difference 2.55e-04 (tolerance 0.002) |
| Monitoring | kube-prometheus-stack with the same values as locally; every Prometheus target up (api 3, kubelet 6, node-exporter 2) |
| From outside | `/health` answered through the load balancer, from the one allowed address only |
| Latency | about 2.0 s per lesion with 1.5 CPU and 2 threads per Pod: twice the 1.0 s estimate |
| Teardown | 17 destroyed; the leftover check found nothing; project deleted |
| Cost | 37,937 VND before credits, about $1.47; 0 after the trial credit |

## Second run: Jenkins deploys to GKE

The pipeline's opt-in stage `GKE deploy` ran in a build started with `DEPLOY_GKE=true`. The build waited for an
approval. While it waited, a 1-hour token of the CI service account was minted by impersonation, with no key file.
After the approval, the stage pushed the build's image to Artifact Registry, upgraded the chart on GKE and ran smoke and
parity on a GKE Pod. The build ended UNSTABLE only because minikube was stopped on purpose; the GKE stage itself
was green. A second build was rejected at the prompt and ended ABORTED, with nothing pushed or deployed.

| What | Result |
|---|---|
| Plan, apply | 22 resources (17 plus the CI identity); apply 10 min 39 s |
| Build 22 | prompt 72 s after the start; push 40.4 s; rollout 4 min 36 s, one Pod at a time; smoke and parity (2.55e-04) on a GKE Pod in 26.4 s; whole build 20 min 9 s |
| Console of build 22 | none of the project, endpoint, registry path, bucket, e-mail addresses or token was printed |
| Teardown | 22 destroyed; the leftover check found nothing; project deleted about 2 h after the apply started |
| Cost | 19,332 VND before credit (Compute Engine 13,051; Kubernetes Engine 5,232; Networking 1,049; Artifact Registry 0); 0 after the credit |

The steps of this run are in [deploy/README.md](../deploy/README.md), and the stage itself in
[ci-cd.md](ci-cd.md#the-gke-stage).

## Cost control

A budget made by hand in the console comes before anything else, and Terraform adds one more. Both alert on the
cost before credits. A cluster left running would cost about $7 a day, and only the teardown stops that.
`make gke-down` uninstalls the releases first, so that no load balancer or disk made by Kubernetes is left billed,
then runs `terraform destroy` and a leftover check by project. Deleting the project is the last guarantee
([deploy/README.md](../deploy/README.md#teardown)).

## Screenshots

Taken during the two runs. Project IDs, e-mail addresses, IP addresses and billing IDs are left out or blurred.
Click a screenshot for the full size.

| | | |
|---|---|---|
| <a href="images/gke-terraform-apply.png"><img src="images/gke-terraform-apply.png" alt="Terraform apply output, filtered: each resource's creation time, the cluster after 7m59s and the node pool after 1m17s; Apply complete, 17 added, 0 changed, 0 destroyed" width="200"></a><br>Terraform apply: 17 added | <a href="images/gke-plan-no-changes.png"><img src="images/gke-plan-no-changes.png" alt="Second terraform plan: No changes. Your infrastructure matches the configuration." width="200"></a><br>Second plan: no changes | <a href="images/gke-nodes.png"><img src="images/gke-nodes.png" alt="kubectl get nodes on the GKE cluster: two nodes Ready, version v1.36.4-gke.2377000" width="200"></a><br>2 nodes Ready |
| <a href="images/gke-verify-model.png"><img src="images/gke-verify-model.png" alt="Init container log of each of the three GKE pods: sha256 check passed, 18 files match manifest.json" width="200"></a><br>sha256 check in each Pod | <a href="images/gke-pods.png"><img src="images/gke-pods.png" alt="GKE: deployment milk10k-api 3 of 3, three Pods running on the two nodes, no restarts" width="200"></a><br>3/3 Pods on two nodes | <a href="images/gke-loadbalancer.png"><img src="images/gke-loadbalancer.png" alt="Service milk10k-api of type LoadBalancer with the addresses blurred; curl to /health through it returns status ok; no ingress-nginx pods in the cluster" width="200"></a><br>`/health` through the load balancer; no Ingress NGINX |
| <a href="images/gke-grafana-nodes.png"><img src="images/gke-grafana-nodes.png" alt="Grafana Node Exporter dashboard for one GKE node: CPU usage, load average, memory usage at 25.4 percent, disk I/O and disk space" width="200"></a><br>Grafana: one GKE node | <a href="images/gke-grafana-pods.png"><img src="images/gke-grafana-pods.png" alt="Grafana Kubernetes Compute Resources Namespace (Pods) for milk10k on GKE: three API pods, CPU requests 1.5 and limits 2, memory 1.94 to 2.12 GiB of the 2.5 GiB limit, no swap" width="200"></a><br>Grafana: the 3 API Pods against requests and limits | <a href="images/gke-grafana-api.png"><img src="images/gke-grafana-api.png" alt="Grafana dashboard MILK10k: API on Kubernetes on GKE: request rate by route and status, latency, predictions per pod, 3 API targets up, model ready 1 in each of the three pods" width="200"></a><br>Grafana: API dashboard, 3 targets, model ready in each Pod |
| <a href="images/gke-prom-targets.png"><img src="images/gke-prom-targets.png" alt="Prometheus query sum by (job) (up) on GKE: kubelet 6, kube-state-metrics 1, operator 1, node-exporter 2, prometheus 2, apiserver 1, grafana 1, api 3" width="200"></a><br>Prometheus: targets up per job, api 3 | <a href="images/gke-ci-approval.png"><img src="images/gke-ci-approval.png" alt="Jenkins build 22 waiting in stage GKE deploy: the prompt Deploy milk10k-api:22-881d700 to GKE? with the buttons Deploy to GKE and Abort; Kubernetes unstable, earlier stages green" width="200"></a><br>Build 22 waits for the approval | <a href="images/gke-ci-stages.png"><img src="images/gke-ci-stages.png" alt="Jenkins build 22 started with DEPLOY_GKE: the GKE deploy stage green after the approval; Kubernetes unstable because minikube was stopped" width="200"></a><br>Build 22: GKE deploy green |
| <a href="images/gke-ci-console.png"><img src="images/gke-ci-console.png" alt="Console excerpt of the GKE deploy stage: static values present, approved by admin, token ok with about 59 min left, pushed and deployed milk10k-api:22-881d700, smoke PASS on ready, health, predict and metrics, HTTP parity max diff 2.55e-04, clean-up done, Finished UNSTABLE" width="200"></a><br>The stage's console: token, push, deploy, smoke, parity | <a href="images/gke-ci-pods.png"><img src="images/gke-ci-pods.png" alt="Three GKE pods ready on image milk10k-api:22-881d700 after the Jenkins deploy" width="200"></a><br>3 Pods on the build's tag | <a href="images/gke-ci-image.png"><img src="images/gke-ci-image.png" alt="Artifact Registry image list for milk10k-api: tag 22-881d700 pushed by Jenkins, and the manually pushed tag with the preflight test tag" width="200"></a><br>The build's tag in Artifact Registry |
| <a href="images/gke-teardown.png"><img src="images/gke-teardown.png" alt="After make gke-down: the leftover check finds 0 clusters, VMs, disks, forwarding rules, registries and buckets" width="200"></a><br>Leftover check after teardown: all 0 | <a href="images/gke-project-deleted.png"><img src="images/gke-project-deleted.png" alt="The test project after deletion: lifecycle state DELETE_REQUESTED" width="200"></a><br>Project deleted | <a href="images/gke-budget.png"><img src="images/gke-budget.png" alt="Budget edit page: savings programs and other savings unticked, target amount 250,000 VND, alert thresholds 25, 50, 90 and 100 percent on actual spend, cost trend chart with the run's month" width="200"></a><br>The budget: 250,000 VND, alerts on actual spend |
| <a href="images/gke-cost.png"><img src="images/gke-cost.png" alt="Cloud Billing report grouped by SKU with savings none: 37,937 VND for the first run, largest lines E2 instance core 16,285, zonal Kubernetes clusters 9,894, E2 instance RAM 8,731" width="200"></a><br>Bill of the first run: 37,937 VND | | |
