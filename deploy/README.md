# Cloud: the API and its monitoring on GKE, provisioned with Terraform

> **Research model, not a medical device.** Model weights: CC BY-NC 4.0, MILK study team, non-commercial use only.
> They are never in the image or in git; during the test they sit in a private bucket that is deleted with everything
> else.

This folder runs the same Helm chart as the local cluster ([`k8s/`](../k8s/README.md)) on a short-lived Google
Kubernetes Engine cluster: the API with 3 replicas, Prometheus and Grafana from kube-prometheus-stack, the image in
Artifact Registry and the model package in Cloud Storage. Terraform creates and destroys the cloud resources; the
whole test is meant to run for a few hours and then be removed, project included.

**Status (2026-12-03): run twice, end to end, each time torn down and the project deleted; the second run deployed through Jenkins behind an approval ([Second session](#second-session-jenkins-deploys-to-gke-behind-an-approval-56-december)).** Measured results are in
[First run](#first-run-2026-11-30-measured), the real cost in [Cost](#cost) (37,937 VND before credits, about $1.47;
0 after the trial credit); what is still marked **[verify]** below was not settled by that run.

| File | What it is |
|---|---|
| [`terraform/versions.tf`](terraform/versions.tf) | Terraform and google provider pins, local state, provider settings |
| [`terraform/variables.tf`](terraform/variables.tf) | Inputs with checks (no world-open network, zonal location) |
| [`terraform/main.tf`](terraform/main.tf) | APIs, registry, private model bucket, node identity, Workload Identity, cluster, node pool |
| [`terraform/ci.tf`](terraform/ci.tf) | Identity of the Jenkins GKE stage: service account `milk10k-ci` (1-hour tokens by impersonation, no key), its three bindings |
| [`terraform/budget.tf`](terraform/budget.tf) | Budget alert on the project |
| [`terraform/outputs.tf`](terraform/outputs.tf) | Registry path, bucket name, cluster name, CI service account, endpoint and CA (sensitive) (read by `scripts/gke.sh`) |
| [`../k8s/ci-rbac-gke.yaml.tmpl`](../k8s/ci-rbac-gke.yaml.tmpl) | Role and RoleBinding of the CI service account in namespace `milk10k` (rendered at run time: the subject contains the project ID) |
| [`terraform/terraform.tfvars.example`](terraform/terraform.tfvars.example) | Template of `terraform.tfvars` (gitignored: project and billing IDs, your IP) |
| [`terraform/.terraform.lock.hcl`](terraform/.terraform.lock.hcl) | Provider hashes, committed so every init installs the same build |
| [`terraform/.tflint.hcl`](terraform/.tflint.hcl) | tflint with the Google ruleset (static rules only) |
| [`../k8s/values-gke.yaml`](../k8s/values-gke.yaml) | Chart values for GKE: image from the registry, model from the bucket, 1.5 CPU per Pod |
| [`../k8s/monitoring/values-kps-gke.yaml`](../k8s/monitoring/values-kps-gke.yaml) | The one monitoring change for GKE (kube-dns instead of CoreDNS) |
| [`../scripts/gke.sh`](../scripts/gke.sh) | The steps behind `make gke-*` (explicit kube context and project on every call) |
| [`../scripts/gke_ci.sh`](../scripts/gke_ci.sh) | The Jenkins stage `GKE deploy` (inside the Jenkins container): token checks, push, deploy, smoke + parity, clean-up |

## What gets created

| Resource | Why | Cost while it exists |
|---|---|---|
| GKE Standard cluster, **zonal** (`us-central1-a`) | Control plane | $0.10/h management fee, covered by the GKE free tier (one zonal or Autopilot cluster per billing account) |
| Node pool: **2 × e2-standard-4** (8 vCPU, 32 GB), 50 GB pd-balanced each, fixed size | Runs 3 API Pods + monitoring | 2 × $0.134/h + disks |
| Artifact Registry repository `milk10k` (Docker, immutable tags) | The API image (about 640 MB) | 0.5 GB free, then $0.10/GB-month: cents |
| Cloud Storage bucket `<project>-milk10k-model`, **private** | The model package (1.4 GB) for the Pods | cents per month |
| Service account for the nodes (log/metric writer, registry reader) | Instead of the Compute Engine default account (Editor) | free |
| Service account `milk10k-ci` for the Jenkins GKE stage: registry writer on the one repository, cluster viewer, Token Creator for your account only on it; RBAC in namespace `milk10k` | Jenkins on the laptop deploys with a 1-hour token minted while the build waits for approval; no key file | free |
| Workload Identity binding: the API's Kubernetes ServiceAccount may read the bucket | No key file anywhere | free |
| Budget with alerts at 25 / 50 / 90 / 100 % and on the forecast | Early warning (a budget never stops spending) | free |
| Created by Kubernetes, not Terraform: a load balancer only while the API is exposed | The outside-the-cluster check | $0.025/h |

## Design choices

| Topic | Choice | Why |
|---|---|---|
| Mode | **Standard, zonal**, fixed node count, upgrade surge 0 | The free tier covers a zonal cluster's fee; nodes and quota use are predictable; node-exporter (host metrics) is allowed. Autopilot rejects node-exporter (host network, host PID, host paths) and sizes its own nodes. A surge node during an upgrade would be a 9th vCPU |
| Size | 8 vCPU (2 × e2-standard-4): the smallest shape that runs 3 replicas and the monitoring, inside the quotas read in step 6 (`CPUS_ALL_REGIONS` 12 in this account) | 3 Pods at the chart's 3 CPU would need 9 vCPU, more than two nodes offer (three nodes would be 12 vCPU, the whole all-regions limit, and about $0.40/h); on GKE each Pod requests **1.5 CPU** (limit 2) and runs **2 ONNX Runtime threads**, memory unchanged (2.5 GiB). Latency measured on GKE: about 2.0 s per lesion (median 2.05 s at the client, 1.78 s mean inside the API), twice the 1.0 s estimate |
| Image | Built on your machine, pushed with `docker push` through gcloud's credential helper | No change to Jenkins or Compose; no key file; tags are immutable in the registry: a pushed tag is never overwritten, so a rebuild needs a **new tag** (the push of an existing one is refused) |
| Model | Private bucket + Workload Identity + an init container (`gcloud storage cp`, official Google Cloud CLI image pinned by digest) into the Pod's own `emptyDir`, then the existing sha256 check of every file | Same "mounted read-only, never in the image" rule as locally; the init container's CPU is not added to the Pod's steady request (a FUSE sidecar would be); the package exists only in the bucket and in running Pods |
| Bucket | Uniform bucket-level access, public access prevention **enforced**, no versioning, **no soft delete**, `force_destroy` | No object can be made public; `terraform destroy` removes the bucket with the package inside and leaves no recoverable copy |
| Access | ClusterIP + `kubectl port-forward` by default; for the outside check only, a `LoadBalancer` limited to **your IP/32** (`loadBalancerSourceRanges`), removed right after | The API and the control plane are not open to the internet (ClusterIP; the control plane answers only your IP). The nodes do have public IPv4 addresses, and the default network normally allows SSH, RDP and ICMP from anywhere; Container-Optimized OS nodes have no SSH keys, so nobody can log in (no Terraform change for this). The chart refuses a LoadBalancer without source ranges or with `0.0.0.0/0`. No Ingress controller (the community Ingress NGINX is retired) |
| Control plane | Authorized networks = your IP/32 (`admin_cidrs`) | kubectl and Helm work only from your machine |
| Monitoring | kube-prometheus-stack, the same pinned chart and values file as locally, plus a GKE overlay; Google's managed Prometheus collection off | Same dashboards and alerts as on minikube; the managed collectors would cost CPU in an 8 vCPU budget |
| State | Terraform's **local** backend (`terraform/terraform.tfstate`, gitignored, never printed) | One operator, a few hours, then destroy. Kept until the leftover check is empty; the teardown below also works without it |
| Budget | In Terraform **and** a hand-made one created first in the console | The console budget exists before anything else is created; both alert on the cost **without credits** (with credits the net cost is 0 on a trial, and nothing would ever fire) |

## Cost

Prices for `us-central1`, on demand, November 2026. VM prices from a third-party mirror of Google's price list
(gcloud-compute.com, updated 2026-11-22; matched by the bill below); the GKE fee, free tier, load balancer and registry
prices from Google's pricing pages; disk and external IP prices could not be read (assumed small; see the bill below).

| Item | Per hour |
|---|---:|
| 2 × e2-standard-4 | $0.268 |
| 2 × 50 GB pd-balanced boot disk | about $0.014 (bill: about $0.014) |
| 2 node external IPv4 addresses | about $0.01 (no such line in the bill) |
| Cluster management fee ($0.10/h) | $0 assumed (free tier credit); the bill shows it in the gross cost, $0.10/h |
| Load balancer forwarding rule, only while exposed | $0.025 |
| Registry and bucket (a few GB) | under $0.001 |
| **Total** | **about $0.29/h, $0.32/h with the load balancer** |

| How long | Cost |
|---|---:|
| One test session (about 3 hours up) | about $1–2 (measured: $1.47 gross for about 3.8 hours) |
| A day left running | about $7–8 |
| **Forgotten for 30 days** | **about $210–230**. On a Free Trial that was never upgraded, the $300 credit would run out after about 39 days; then Google stops the resources and nothing is charged to the card. On an upgraded (paid) account the card is charged after the credit. |

Alternatives priced the same way: the same nodes on Spot about $0.18/h (can be preempted during the demo);
Autopilot with the same Pod requests about $0.26/h by calculation (3 API Pods of 1.5 vCPU and 2.5 GiB plus the monitoring requests: 4.9 vCPU and 8.5 GiB at $0.0445 per vCPU-hour and $0.0049225 per GiB-hour in `us-central1`; the rates come from search results quoting Google's pricing page and were not re-read on the page; Autopilot's minimum Pod sizes and system Pods are not included, and no Autopilot cluster was run, so this is not verified yet); a regional cluster with one node per zone
about $0.51/h (12 vCPU, the whole all-regions limit, and the fee is not covered).

**Measured: the first run (2026-11-30), read from the bill on 2026-12-01.** Billing → Reports for the project, grouped by
SKU, Savings "None" (`gke-cost.png`). Gross cost before credits **37,937 VND**, about **$1.47** at about 25,800 VND/USD
(the rate implied by the cluster fee line: 9,894 VND for 3.83 hours at $0.10/h; approximate, not an official rate). Net
cost after credits **0 VND**: the Free Trial credit paid all of it.

| SKU (the 10 largest of 33; the other 23 add up to about 1 VND) | Usage | VND | about USD |
|---|---|---:|---:|
| E2 Instance Core running in Americas | 28.88 vCPU hours (8 vCPU × 3.61 h) | 16,285 | 0.63 |
| Zonal Kubernetes Clusters (the management fee) | 3.83 hours | 9,894 | 0.38 |
| E2 Instance Ram running in Americas | 115.54 GiB hours (32 GiB × 3.61 h) | 8,731 | 0.34 |
| Balanced PD Capacity | 0.5 GiB month | 1,292 | 0.05 |
| Networking Private Service Connect Partner Select End Point **[unidentified]** | 3.76 hours | 972 | 0.04 |
| Network Intelligence Center: three SKUs (Network Analyzer, Topology and Performance, Internet to Google Cloud Performance) **[unidentified]** | 9 counts each | 698 | 0.03 |
| Cloud Load Balancer Forwarding Rule Minimum | 0.1 hours | 64 | under 0.01 |
| Network Data Transfer Out via Carrier Peering Network | 0 GiB | 0 | 0 |

- **Against the estimate.** Nodes and disks (the two E2 lines and the disk line) cost 26,308 VND, about $1.02 for
  3.61 node hours, about $0.28/h: the table above (nodes $0.268/h, disks $0.014/h) holds, and the VM price of the
  third-party mirror matches ($0.134 per e2-standard-4 hour at the implied rate). The estimate of about $1.1–1.2 for
  nodes, disks and addresses over the run was a little high: no line for the node addresses appears.
- **The management fee is in the gross cost.** The table above counted it as $0 (free tier credit). The bill shows it
  as "Zonal Kubernetes Clusters", 9,894 VND (about $0.38, a quarter of the gross cost); on a trial the credit pays
  everything, so whether the GKE free tier credit applied cannot be seen here. Gross $1.47 = nodes and disks $1.02 +
  fee $0.38 + small items $0.07.
- **Small items, not identified.** "Private Service Connect Partner Select End Point" (about $0.01/h for about the
  cluster's lifetime) and three "Network Intelligence Center" lines (about 700 VND together) were not in the estimate
  and are not created by this repository's code **[unidentified]**.
- **Days in the report** are Pacific time: the run (05:52–09:43 UTC on 30 Nov) shows on 29 and 30 Nov.
- **No budget e-mail was expected:** 37,937 VND is about 15 % of 250,000, below the first threshold (25 %).

**How to check the bill (next day).** Billing → Reports for the project, grouped by SKU, Savings "None" (gross cost),
with no billing account ID, e-mail or project ID in the shot (`gke-cost.png`). That the budget follows the gross cost:
in the **same calendar month** as the run, its **amount spent** must be above 0; after a month boundary the budget list
shows the new period (0.00 of the budget), so open the budget's **Edit** page: its **Cost trend** chart shows the
previous month (`gke-budget.png`), and the budget list's "**No credits used**" label confirms that credits are
excluded. The budget e-mails lag by about a day.

## Quotas and other risks

- **CPU quota.** Measured in this account (step 6, 2026-11-29, usage 0): `CPUS` 32 in us-central1 and
  `CPUS_ALL_REGIONS` 12 in total. These are the values of this account, not a rule for every trial: the step stays a
  measurement, and with less than 8 CPUs you stop (upgrading the account is the owner's decision). 2 × e2-standard-4 =
  8 vCPU fits with 4 to spare; the design is not resized for that (cost and the 1.5 CPU per Pod stay as designed), and
  no other VM may run in the project meanwhile.
- **SSD quota.** Measured 250 GB. pd-balanced disks count as SSD: 2 × 50 GB = 100 GB (the default pool's temporary
  disk is pd-standard). **In-use IP addresses:** measured 4; 2 nodes + 1 load balancer = 3.
- **Scheduling.** Measured: each e2-standard-4 node offers 3,920m CPU and 13.0 GiB to Pods (7.84 vCPU in total); with
  the API (3 × 1.5), monitoring and GKE's own Pods the CPU requests were 2,459m (62 %) and 3,635m (92 %) on the two
  nodes, memory requests 34 % and 47 %. A rollout replaces one Pod at a time (no extra Pod).
- **Default node pool warning.** `terraform validate` warns that `remove_default_node_pool` is deprecated for clusters
  from GKE 1.36.4-gke.1469000 on. The replacement (no default pool at all) fails on older versions, and the default
  version of the release channel can only be read with the account, so the setting that works on every version stays.
  Read in step 8 of the first run: REGULAR's default was 1.36.4-gke.2377000 (past that mark); the setting was kept
  (owner) and worked: the temporary default pool was created and removed inside the cluster's 8-minute create.
- **Workload Identity without a mounted token.** The Pods mount no ServiceAccount token (`automountServiceAccountToken:
  false`); the GKE metadata server answered the init container without one (confirmed in the first run: 1.4 GB copied
  in 46 s).
- **Init image as non-root.** The Google Cloud CLI image runs as root by default; here it runs as uid 10001 with a
  read-only root and its configuration in a memory volume (confirmed in the first run).
- **Cost.** A cluster that is not torn down keeps costing about $7 a day. The budget alerts warn; only the teardown stops it.
- **Credentials on this machine.** gcloud may already hold another login. Every gcloud call here runs in a dedicated
  configuration (`milk10k`) with an explicit `--project`, and every kubectl/Helm call names the context `milk10k-gke`.
  kubectl itself gets its token from `gke-gcloud-auth-plugin`, which uses the **active** gcloud configuration and caches
  the token for an hour in `~/.kube/gke_gcloud_auth_plugin_cache`: before any kubectl command typed by hand, run
  `export CLOUDSDK_ACTIVE_CONFIG_NAME=milk10k` in that terminal (`scripts/gke.sh` does it itself). In the first run a
  hand-typed kubectl without it renewed the token under another account: every later call was Forbidden (and the
  error message shows that account's e-mail) until the cache file was removed.

## Offline checks

None of these needs a Google Cloud account; they were run before the first apply (November 2026).

| Check | Command | Result |
|---|---|---|
| Format, provider install, validation, lint | `make tf-check` | passed (Terraform 1.17.2, google provider 8.12.0, tflint 0.66.0 + Google ruleset 0.41.0); one deprecation warning (see above) |
| The same checks in Jenkins | stage `Terraform` (`scripts/ci_tf_check.sh`, after the tests, every build) | fmt, init with the committed lock file, validate, tflint; red on a finding, UNSTABLE if the tools cannot run ([ci/README.md](../ci/README.md#the-pipeline)) |
| The checks can fail | an unformatted file and an invalid machine type in a copy | `fmt -check` exit 3, tflint exit 2 |
| Chart with the GKE values, schema check | `make gke-render` | 4 objects (ServiceAccount, Service, Deployment, ServiceMonitor), rendered twice (ClusterIP and LoadBalancer): kubeconform counts 8 resources in 2 files, 6 valid against the Kubernetes v1.34.12 schemas (newest published for kubeconform), 2 skipped (the ServiceMonitor is a CRD with no published schema), 0 invalid |
| Monitoring with the GKE overlay | `helm template` of the pinned chart with both values files | renders; only the CoreDNS objects are gone; kubeconform: no invalid object |
| Local renders unchanged | `helm template` of 7 local combinations before and after the GKE additions | byte-identical |
| Chart guards, Terraform safety settings, `scripts/gke.sh` with stand-in binaries | `pytest tests/test_gke_config.py` | 41 passed: no hostPath on GKE, fetch before sha256 check, LoadBalancer without ranges or with `0.0.0.0/0` refused, private bucket with `force_destroy`, budget without credits, placeholders only; teardown paths (unreachable cluster, failed destroy, failed lists), kube and Docker clean-up, `/health` retry after expose, gcloud notes on stderr not counted as leftovers |

## What you need

- The local tools of the [Ubuntu guide](../docs/install-ubuntu.md) and of [`k8s/`](../k8s/README.md#what-you-need)
  (Docker, kubectl, Helm), and:
  - **Terraform 1.17.2**: the `linux_amd64` zip from `releases.hashicorp.com/terraform/1.17.2/`, checked against
    `terraform_1.17.2_SHA256SUMS`, whose signature (`.sig`) is checked with HashiCorp's key (fingerprint
    `C874 011F 0AB4 0511 0D02 1055 3436 5D94 72D7 468F`); the binary into `~/.local/bin`.
  - **gcloud** 593.0.0 with `gke-gcloud-auth-plugin` (Google's apt repository; Ubuntu packages `google-cloud-cli`
    and `google-cloud-cli-gke-gcloud-auth-plugin`).
  - Optional checks: **kubeconform** v0.8.0 and **tflint** v0.66.0 (GitHub releases, checked against the release's
    checksum file).
- The model package, verified: `scripts/fetch_model.sh --check artifacts/model_package/final-P1a-kg-onnx`.
- The API image built locally with a pinned tag: `docker build -t milk10k-api:<tag> serving`.

## Run it (the first run is also the check of this guide)

**Before running** (the account is already registered in this run; the trial's 90 days started at sign-up):

- [ ] Offline checks pass on the commit you will use: `make tf-check gke-render test lint`.
- [ ] Model package verified and the image built (above); write the tag down. Stop the local cluster first so the
  build has the memory: `minikube stop -p milk10k`.
- [ ] Sample lesions present for the parity test, if you have the dataset: `make sample SAMPLE_DATA_DIR=<dataset>`.
- [ ] Your public IPv4 address known (it becomes `admin_cidrs` and the load balancer's source range; never commit it,
  never paste it). Check it with `curl -4 -s https://ifconfig.me` and compare by eye (see [Your IP changed](#your-ip-changed)).
- [ ] A free afternoon: the run takes about 2–3 hours, the teardown 20 minutes. Set a phone alarm for **3 hours after
  the apply** (step 8): budget e-mails lag by about a day and the first alert comes late, so the alarm is the real stop.

Who does what: **you** = the account owner in the browser or the terminal; **agent** = commands run from this
repository on your go. Times are estimates; the first run's are in brackets.

| # | Who | Step | Command or place | Time | Cost |
|---:|---|---|---|---|---|
| 1 | you | Register the Free Trial; note the billing account's **currency** | console.cloud.google.com | 10 min | $0 |
| 2 | you | **Budget first**: Billing → Budgets & alerts → create; all projects, all services; about 10 USD **in the billing account's currency** (this run: 250,000 VND, about $9.7 at the rate implied by the bill); thresholds 25 / 50 / 90 / 100 %, all on actual spend; in the **Savings** group (Savings programs, Other savings; all ticked by default) untick every box so the alert follows the gross cost | console, see [the details](#steps-17-in-detail) | 5 min | $0 |
| 3 | you | A project only for this test, **created in the console** (the gcloud login of step 4 comes after it), linked to the billing account | console: project picker → New project; check the link under Billing → My projects | 5 min | $0 |
| 4 | you | Own gcloud configuration and logins, in a **separate terminal** (never with `!` inside Claude Code: the output contains your e-mail) | the five commands in [the details](#steps-17-in-detail) | 5 min | $0 |
| 5 | you | Enable the 9 APIs; `services list --enabled` then shows about 41 APIs (defaults and dependencies), not 9 | the two commands in [the details](#steps-17-in-detail) | 3 min | $0 |
| 6 | you | **Read the quotas** (a measurement, not an assumption); stop below 8 CPUs, 100 GB SSD or 3 addresses | the two commands in [the details](#steps-17-in-detail) | 2 min | $0 |
| 7 | you | `terraform.tfvars` from the example, mode 600: project ID, billing account, `admin_cidrs = ["<your IP>/32"]`, budget in the billing account's currency, `ci_token_creator` (your Google account's e-mail, for the Jenkins GKE stage); **you type the values yourself in an editor** (no `echo`, no heredoc, never pasted) | `cd deploy/terraform && cp terraform.tfvars.example terraform.tfvars && chmod 600 terraform.tfvars` | 3 min | $0 |
| 8 | agent | Preflight, init, plan (review the resource count: 22 to add since the CI identity was added; 17 in the first run), apply; the budget is created first (the cluster depends on it, so a failing budget stops the apply before any node exists) | first `curl -4` check of your IP (see [Your IP changed](#your-ip-changed)); `gcloud container get-server-config --configuration=milk10k --project="$GKE_PROJECT" --zone us-central1-a --format="value(channels)"` (the version question above); `make gke-preflight tf-init tf-plan`, then `make tf-apply`; **set the phone alarm for 3 hours later** | 10–15 min (first run: apply 9 min 48 s) | from here on about $0.29/h |
| 9 | agent | Cluster access; second plan must show no changes | `make gke-credentials` (`kubectl --context milk10k-gke get nodes`), `make tf-plan` → "No changes"; by hand: `export CLOUDSDK_ACTIVE_CONFIG_NAME=milk10k` first | 3 min | |
| 10 | agent | Image to the registry (afterwards the local tag with the registry path is removed again; `milk10k-api:<tag>` stays. Until 2026-12-03 it stayed behind: one from the first run was found and removed) | `make gke-registry-login gke-push TAG=<tag>` | 5–15 min (upload speed; first run 25 s) | |
| 11 | agent | Model package to the private bucket | `make gke-model-upload` | 5–20 min (1.4 GB upload; first run 30 s) | |
| 12 | agent | Prometheus + Grafana | `make gke-monitoring` | 5 min (first run 3 min 30 s) | |
| 13 | agent | API, 3 replicas; each Pod logs its sha256 check | `make gke-deploy TAG=<tag>` | 5–10 min (first run 108 s) | |
| 14 | agent | Smoke test and sample-lesion parity through a port-forward | `make gke-test` | 2 min (first run 22 s) | |
| 15 | agent | Outside the cluster: load balancer for your IP only, `curl /health`; no Ingress NGINX; then remove the load balancer | in **your own terminal** (your IP never reaches the agent; the recipe does not echo it): `make gke-expose CIDR="$(curl -4 -s https://ifconfig.me)/32"` (the first `/health` may time out while the load balancer warms up: the script retries for 3 minutes), `kubectl --context milk10k-gke get pods -A -l app.kubernetes.io/name=ingress-nginx` (empty); then the agent runs `make gke-unexpose` | 5 min | +$0.025/h |
| 16 | agent + you | Grafana and Prometheus by port-forward; you take the screenshots | `kubectl --context milk10k-gke -n monitoring port-forward --address 127.0.0.1 svc/kps-grafana 13000:80` (user admin, password in `k8s/secrets/grafana-admin-password`), Prometheus on 19090 as in `k8s/` | 20 min | |
| 17 | you | **Teardown** (next section); `terraform destroy` asks for `yes`, so it runs in your terminal | `make gke-down` | 15–20 min | stops the cost |
| 18 | you | **Delete the project** and check | `gcloud projects delete "$GKE_PROJECT" --configuration=milk10k` | 2 min | $0 |

### Steps 1–7 in detail

Rules for the whole run: every gcloud command runs in the dedicated configuration `milk10k` (`--configuration=milk10k`)
and, once the project exists, with an explicit project. No key file is ever created or downloaded: a login is
`gcloud auth login --configuration=milk10k` and `gcloud auth application-default login`; if a page or command offers "Create key", say no.
Never upgrade the trial account (ignore "Activate" or "Upgrade" banners). Never paste the billing account ID, your
e-mail, your IP or the contents of `terraform.tfvars`.

**1. Register** the Free Trial and note the billing account's currency (Billing → Account management).

**2. Budget** (console only). Billing → Budgets & alerts → Create budget: all projects, all services, monthly; credits:
the page shows a **Savings** group ("Savings programs" and "Other savings"), all ticked by default, with the sentence
"Budget tracks the total cost minus any applicable selected credits": **untick every box**, so the alert follows the
gross cost (on a trial the net cost is always 0 and nothing would ever fire). Amount: "Specified amount" in the
billing account's currency, about 10 USD (this run: 250,000 VND, about $9.7 at the rate implied by the bill). Thresholds 25, 50,
90 and 100 %, all on actual spend; e-mail to billing admins and users.
*Check on the next day:* in the same calendar month, the budget must show an **amount spent** above 0 once the cluster
has run (at 0 the credits are still being subtracted and the alert would never fire); after a month boundary, use the
**Cost trend** chart of the budget's Edit page and the "No credits used" label instead (see [Cost](#cost)).

**3. Project** (console only; the gcloud login of step 4 needs the project, so the console creates it).
Project picker → New project: name `milk10k-gke`, ID `milk10k-gke-<4 random digits>` (6–30 characters, lowercase, digits
and hyphens; it cannot be changed later), no organization. Then check Billing → My projects: the project must be linked
to the billing account (a link, not an upgrade).

**4. Configuration and logins**, in a **separate terminal** (never with `!` inside Claude Code: the output contains your
e-mail):

```bash
gcloud config configurations create milk10k --no-activate
gcloud auth login --configuration=milk10k
gcloud config set project <project id> --configuration=milk10k
gcloud auth application-default login
gcloud auth application-default set-quota-project <project id>
```

`create` without `--no-activate` would switch the machine's active configuration. Application Default Credentials are
**machine-wide**, one file for every configuration: `gcloud auth application-default revoke` at the end also ends any
older ADC login on this machine. Check: `gcloud config list --configuration=milk10k` shows the project (hide the
`account` line before pasting anything) and `gcloud config configurations list` still shows `default` as the active one.

**5. APIs** (the nine of `locals.apis` in `terraform/main.tf`):

```bash
gcloud services enable artifactregistry.googleapis.com billingbudgets.googleapis.com cloudresourcemanager.googleapis.com compute.googleapis.com container.googleapis.com iam.googleapis.com iamcredentials.googleapis.com serviceusage.googleapis.com storage.googleapis.com --configuration=milk10k --project=<project id>
gcloud services list --enabled --configuration=milk10k --project=<project id>
```

The list shows about 41 APIs: the nine plus the defaults of a new project and their dependencies. A screenshot of it
(`gke-apis.png`, not taken in the first run) must be filtered to the relevant names.

**6. Quotas** (a measurement: read them, do not assume them). Stop below 8 CPUs, 100 GB SSD or 3 addresses; upgrading the
account is then the owner's decision, not a step of this guide.

```bash
gcloud compute regions describe us-central1 --configuration=milk10k --project=<project id> --format="table(quotas.metric,quotas.limit,quotas.usage)" --flatten=quotas | grep -E "^(METRIC|CPUS|SSD_TOTAL_GB|IN_USE_ADDRESSES) "
gcloud compute project-info describe --configuration=milk10k --project=<project id> --format="table(quotas.metric,quotas.limit,quotas.usage)" --flatten=quotas | grep -E "^(METRIC|CPUS_ALL_REGIONS) "
```

Values read in this run (the account's own, 2026-11-29, usage 0 everywhere):

| Metric | Limit | The plan needs |
|---|---:|---:|
| `CPUS` (us-central1) | 32 | 8 |
| `CPUS_ALL_REGIONS` (total) | 12 | 8 |
| `SSD_TOTAL_GB` | 250 | 100 |
| `IN_USE_ADDRESSES` | 4 | 3 |

**7. `terraform.tfvars`**: `cd deploy/terraform && cp terraform.tfvars.example terraform.tfvars && chmod 600 terraform.tfvars`,
then type the values yourself in an editor (not with `echo` or a heredoc, so nothing lands in the shell history). The
budget amount is in the billing account's currency (`budget_amount = 250000` for 250,000 VND; the default 20 would be
20 VND and alert at once); leave `budget_currency` unset. `make gke-preflight` checks the mode and that the file is
gitignored, without printing it.

### Your IP changed

The control plane answers only the networks in `admin_cidrs`, so a new public IP (another network, a VPN, a router
restart) makes `kubectl` and Helm time out.

- Check right before the apply (step 8) and right before `make gke-down`: `curl -4 -s https://ifconfig.me`, and compare
  with `admin_cidrs` in `terraform.tfvars` **by eye** (open it in an editor; do not print or paste either value).
- If it changed: edit `admin_cidrs` in the editor, run `make tf-plan` (it must show one in-place change of the cluster
  and nothing else), then `make tf-apply`. Quicker, but it leaves Terraform out of step until the file is edited too:
  `gcloud container clusters update milk10k --zone us-central1-a --enable-master-authorized-networks --master-authorized-networks=<new IP>/32 --configuration=milk10k --project=<project id>`.
  An exposed API needs `make gke-expose CIDR=<new IP>/32` again.
- If it changed before the teardown and you do not fix it: `make gke-down` waits at most 30 seconds, says the cluster is
  not reachable, skips the Helm uninstall, and goes on with `terraform destroy` (it talks to Google's API, not to the
  cluster), the local clean-up and the leftover check. A load balancer made by a Kubernetes Service is then not removed
  by Terraform: the check lists it; delete it with `gcloud compute forwarding-rules delete <name> --region=us-central1 --configuration=milk10k --project=<project id>`, or delete the project.

### First run (2026-11-30): measured

The guide was followed once from step 8 to step 18 on a Free Trial project (billing in VND). All times are wall
clock from this laptop; the cost comes from the billing report the next day.

| What | Result |
|---|---|
| Plan, apply | 17 to add, 0 change, 0 destroy; apply 9 min 48 s (cluster 7 min 59 s, node pool 1 min 17 s); second plan "No changes" |
| GKE version | REGULAR default 1.36.4-gke.2377000; 2 nodes Ready |
| Image push | 25 s (637 MB image, layers already compressed); the list shows the tag plus two untagged manifests (index and build attestation) |
| Model upload | 30 s, 19 objects (manifest + 18 files), 1,431,377,168 bytes, sizes equal to the verified local files |
| Monitoring | `make gke-monitoring` 210 s; Prometheus targets all up: api 3, kubelet 6, node-exporter 2, apiserver, kube-state-metrics, operator, Grafana, Prometheus |
| Deploy | 108 s to 3/3 Ready; init copy from the bucket 46 s per Pod (34 MiB/s); each Pod logged "sha256 check passed: 18 files match manifest.json"; Pods on both nodes (1 + 2), 0 restarts, nothing Pending |
| Pod resources | memory 1.94–2.12 GiB per Pod (limit 2.5 GiB); CPU requests 62 % and 92 % of the two nodes |
| Smoke and parity | smoke passed; parity on the 6 sample lesions passed, max abs diff 2.55e-04 over 3 intact lesions × 12 columns (tolerance 0.002) |
| Latency, one request at a time, one Pod | median 2.05 s per lesion at the client (2.16 s with a clinical image, 1.92 s without); 1.78 s mean inside the API |
| Load balancer | external `/health` answered `{"status":"ok"}` from your IP only (one `/32` source range; GKE adds a deny rule for everything else); the first request timed out and one about 2 minutes later answered; removed after about 9 minutes, forwarding rules 0 within 22 s |
| Teardown | `make gke-down`: 17 destroyed; leftover check 0 for every list; the project then `DELETE_REQUESTED` |

Found in this run and fixed in the guide or the script: `make gke-expose` echoed its command line, CIDR included
(the recipe is silent now); the `/health` check after expose gave up after one 10 s try (it retries for 3 minutes
now); the leftover check counted gcloud's "Listing items under project ..." note (printed on stderr for an empty list)
as one registry (only stdout is counted now, a failed list is still an error); kubectl typed by hand without
`CLOUDSDK_ACTIVE_CONFIG_NAME` renewed its token under another gcloud account (see the risks above); several command
outputs show the project ID (`docker push`, the image list header, the chart's notes after `helm upgrade`), so the
screenshots below use filtered commands; `make gke-credentials` found an unreadable, almost empty `~/.kube/config` on
this machine (gcloud kept a backup of it next to it and wrote a new one).

### Screenshots (you take them; check each for secrets before committing)

Run every command with `$GKE_PROJECT` instead of the literal project ID, so no screenshot shows it; do not show the
billing account ID, your e-mail, your IP or the Grafana password. Before the terminal shots, in that terminal:
`export CLOUDSDK_ACTIVE_CONFIG_NAME=milk10k GKE_PROJECT="$(gcloud config get project --configuration=milk10k)"` and
`PS1='$ '` (a prompt with your user and host name must not be in the picture). Internal cluster addresses (`10.x`)
count as IPs too: the Prometheus target page and Grafana's instance selector show them.

| File in `docs/images/` | What it shows | Step | First run |
|---|---|---:|---|
| `gke-apis.png` | `gcloud services list --enabled --configuration=milk10k --project="$GKE_PROJECT"`, **filtered** to the relevant names (the full list has about 41 lines): container, artifactregistry, storage, compute, iam | 5 | not taken |
| `gke-budget.png` | The budget's Edit page: amount, thresholds on actual spend, Savings unticked, Cost trend chart with the run's month (no account ID) | next day | taken (2026-12-01) |
| `gke-terraform-apply.png` | `make tf-apply 2>&1 \| tee <log outside the repo>` at step 8, then `sed -E 's/ \[id=[^]]*\]//' <log> \| grep -E 'Creation complete\|Apply complete'` (the raw output shows the billing account ID and your IP); delete the log afterwards | 8 | taken (from the saved apply log, filtered) |
| `gke-plan-no-changes.png` | `make tf-plan 2>&1 \| grep -E 'No changes\|Your infrastructure matches'` | 9 | taken |
| `gke-nodes.png` | `kubectl --context milk10k-gke get nodes`: 2 Ready | 9 | taken |
| `gke-image.png` | `gcloud artifacts docker images list "us-central1-docker.pkg.dev/$GKE_PROJECT/milk10k/milk10k-api" --include-tags --format='table(package.basename(),tags,createTime)' --configuration=milk10k --project="$GKE_PROJECT" 2>/dev/null` (the output of `make gke-push` shows the project ID) | 10 | not taken (registry destroyed) |
| `gke-verify-model.png` | `for p in $(kubectl --context milk10k-gke -n milk10k get pods -l app.kubernetes.io/instance=milk10k-api -o name); do echo "$p: $(kubectl --context milk10k-gke -n milk10k logs "$p" -c verify-model \| tail -1)"; done`: one "sha256 check passed: 18 files" line per Pod (the output of `make gke-deploy` shows the project ID in the chart's notes) | 13 | taken |
| `gke-pods.png` | `kubectl --context milk10k-gke -n milk10k get deploy milk10k-api` and `get pods -o custom-columns='NAME:.metadata.name,READY:.status.containerStatuses[0].ready,STATUS:.status.phase,RESTARTS:.status.containerStatuses[0].restartCount,NODE:.spec.nodeName'` (no Pod IPs): 3/3 | 13 | taken |
| `gke-loadbalancer.png` | After `make gke-expose`: `kubectl --context milk10k-gke -n milk10k get svc milk10k-api`, `curl -fsS --max-time 10 "http://<external IP>:8000/health"` with the address read by `kubectl ... -o jsonpath='{.status.loadBalancer.ingress[0].ip}'`, and the empty Ingress NGINX query (the output of `make gke-expose` shows the project ID in the chart's notes; the external IP is the load balancer's, not yours) | 15 | taken |
| `gke-grafana-nodes.png` | Grafana "Node Exporter / Nodes" for a GKE node; crop the variable row (the instance is `<node IP>:9100`) | 16 | taken |
| `gke-grafana-pods.png` | Grafana "Kubernetes / Compute Resources / Namespace (Pods)", namespace milk10k, 3 Pods | 16 | taken |
| `gke-grafana-api.png` | "MILK10k: API on Kubernetes" with 3 Pods (optional) | 16 | taken |
| `gke-prom-targets.png` | Prometheus query `sum by (job) (up)` as a table (`api` 3): the target page shows Pod and node IPs (optional) | 16 | taken |
| `gke-teardown.png` | `scripts/gke.sh leftovers 2>&1 \| sed "s/$GKE_PROJECT/<project>/g"` right after `make gke-down`: every count 0 | 17 | taken |
| `gke-cost.png` | Billing → Reports, grouped by SKU, Savings "None", the day after the run (no account ID, e-mail or project ID) | next day | taken (2026-12-01) |
| `gke-project-deleted.png` | `gcloud projects describe "$GKE_PROJECT" --configuration=milk10k --format="value(lifecycleState)"`: DELETE_REQUESTED | 18 | taken |

### Evidence for the grading row "Use the cloud"

| Claim | Evidence |
|---|---|
| GKE cluster provisioned with Terraform | `terraform/`, `gke-terraform-apply.png`, `gke-plan-no-changes.png`, `gke-nodes.png` |
| API with 3 replicas on GKE (the same chart) | `k8s/values-gke.yaml`, `gke-pods.png`, `gke-verify-model.png` |
| Prometheus + Grafana via Helm on GKE | `k8s/monitoring/values-kps-gke.yaml`, `gke-grafana-nodes.png`, `gke-grafana-pods.png` |
| Image in Artifact Registry, model in Cloud Storage with Workload Identity (no key file) | `gke-verify-model.png`, `gke-pods.png`, `terraform/main.tf`; the push and the bucket upload in [First run](#first-run-2026-11-30-measured) (no image-list screenshot: the registry was destroyed before it was taken) |
| Reachable from outside, restricted, no Ingress NGINX | `gke-loadbalancer.png` |
| Jenkins deploys to GKE behind an approval, with a 1-hour token and no key | `ci/jenkins/`, `Jenkinsfile` (stage `GKE deploy`), `terraform/ci.tf`, `gke-ci-approval.png`, `gke-ci-stages.png`, `gke-ci-console.png`, `gke-ci-pods.png`, `gke-ci-image.png` |
| Cost controlled and torn down | budget code (`terraform/budget.tf`), `gke-budget.png`, `gke-cost.png` (37,937 VND gross, about $1.47; 0 after credits), `gke-teardown.png`, `gke-project-deleted.png` |

## Second session: Jenkins deploys to GKE behind an approval (5–6 December)

The pipeline's opt-in stage `GKE deploy` (Jenkinsfile, [`ci/README.md`](../ci/README.md)) pushes the build's image
to Artifact Registry and upgrades the chart on GKE, but only in a build started with **`DEPLOY_GKE=true`** and only
after you approve it. Jenkins runs on this laptop and holds no long-lived secret: while the build waits at the
approval, you mint a 1-hour token of the CI service account (`make gke-ci-token`, impersonation, no key file), then
approve; the stage uses that token only if it was written after the prompt appeared and at most 10 minutes ago.
Polling builds never wait and never touch GKE (the stage is skipped).

- The service account `milk10k-ci` (Terraform, [`terraform/ci.tf`](terraform/ci.tf)) is **not** the Jenkins Compose
  project `milk10k-ci` ([`ci/compose.yaml`](../ci/compose.yaml)): same words, unrelated things.
- Files on this machine: `ci/secrets/gke/` (gitignored, mode 700), mounted read-only into Jenkins at
  `/run/secrets/gke`. `make gke-ci-static` writes the static values (project, endpoint, CA, registry path, bucket),
  `make gke-ci-token` the token and `minted_at`, `make gke-ci-token-clean` removes the token (`ALL=1`: everything;
  the directory stays). Jenkins reads the static values **once at start** (Configuration as Code), so it is started
  after `gke-ci-static` and restarted after the clean-up. With an empty directory (the normal state) Jenkins starts
  normally: each missing file gives one warning in its log and an empty credential, and the stage stops before its
  prompt.
- Timing (measured 2026-12-03 in test builds with fake values): the stages before `GKE deploy` took 62.5 s in all
  (new Jenkinsfile, Docker build cached, minikube stopped), and the prompt followed the stage's start by 0.3–0.4 s, so
  the prompt appears about 1 minute after the build starts; a changed image or an empty uv cache makes it later.
  The approval wait holds Jenkins' only executor (at most 15 minutes; then the build is aborted). The whole build
  may take 90 minutes, each stage has its own shorter timeout (the GKE stage 45 minutes). minikube stays
  stopped for memory, so the Kubernetes stage reports UNSTABLE as designed and the whole build ends **UNSTABLE**
  with the GKE stage green.

**Before the session (nothing billable yet):** the commits with this stage are on GitHub `main`
(`git rev-list --count origin/main..HEAD` is 0; the job reads its Jenkinsfile from there, a build started before that
runs the old pipeline). Then, still before T0, `make ci-up` with the **empty** `ci/secrets/gke`: Jenkins polls and
runs a catch-up build of the new commits (about 1–2 minutes, UNSTABLE with minikube stopped); let it finish, then
`make ci-down`. A later restart without new commits starts no catch-up build, so no billed time is spent on one.

At most **3 hours from T0**; the stop rules of the first run apply (any failure not explained and fixed in
20 minutes: teardown; the owner says "stop": teardown). **Fallback:** if impersonation fails and cannot be fixed in
15 minutes, **you decide** whether to use your own 1-hour token instead, never the agent and never automatically:
`(umask 077; gcloud auth print-access-token --configuration=milk10k > ci/secrets/gke/token && date -u +%s > ci/secrets/gke/minted_at)`
at the prompt, then approve (that token can do everything your account can, for an hour).

| # | Who | Step | Command or place | Gate |
|---:|---|---|---|---|
| 1 | you | A **new** project in the console, linked to the billing account (the hand-made budget covers all projects already) | steps 1–3 of [the details](#steps-17-in-detail) | |
| 2 | you | Configuration `milk10k` and logins, in a separate terminal | step 4 | |
| 3 | you | The 9 APIs (with `iamcredentials.googleapis.com`) | step 5 | |
| 4 | you | Read the quotas again (stop below 8 CPUs, 100 GB SSD, 3 addresses) | step 6 | stop rule |
| 5 | you | `terraform.tfvars` with the new project ID, billing account, `admin_cidrs`, budget, `ci_token_creator` | step 7 | |
| 6 | agent | `curl -4` IP check by eye; `make gke-preflight tf-init tf-plan`: **22 to add** | | **you approve the plan** |
| 7 | agent | **T0 = the moment `make tf-apply` starts** (write it down); phone alarm for T0 + 3 h | | |
| 8 | agent | `make gke-credentials`, `make gke-registry-login gke-push TAG=<tag>`, `make gke-model-upload`, `make gke-deploy TAG=<tag>` (the first, manual release; the monitoring stack is skipped to save time) | | 3/3 Ready |
| 9 | agent | `make gke-ci-rbac`: Role and RoleBinding for the CI service account, 14 can-i checks | | all as expected |
| 10 | agent | `make gke-ci-static`, then `make ci-up` (Jenkins reads the static values) | | |
| 11 | you | `make gke-ci-token`, then `make gke-ci-preflight TAG=<tag>`: with the **real** token, pods in `milk10k` readable, `kube-system` forbidden, a test tag `preflight-<UTC>` pushed (retries up to 5 minutes while IAM propagates) | your terminal | preflight passed |
| 12 | you | Jenkins → `milk10k` → **Build with Parameters**, tick `DEPLOY_GKE`; **watch the build's Stage View** (Pipeline Overview) from the start: the stage `GKE deploy` asks "Deploy milk10k-api:<build>-<sha7> to GKE?" about **1 minute** after the build starts (72 s in the second session). There is **no popup**: the stage only shows a small blue **pause icon**; click it (or open the build's console) to see the prompt (screenshot) | http://127.0.0.1:8081 | |
| 13 | you | Right away: `make gke-ci-token`, then click **Deploy to GKE**. The prompt waits **15 minutes**; missing them aborts the build (ABORTED, nothing pushed): start a new build. The token must also be at most 10 minutes old when you click | | |
| 14 | pipeline | token check, push `<build>-<sha7>`, `helm upgrade --rollback-on-failure`, rollout status, smoke + parity on a GKE Pod (screenshots) | | stage green |
| 15 | agent | `make gke-ci-token-clean` (the token) | | |
| 16 | agent | `make ci-down`, `make gke-ci-token-clean ALL=1`, `make ci-up` (Jenkins with the empty directory: the static values leave its memory), or leave Jenkins stopped | | `ls -A ci/secrets/gke` empty |
| 17 | you + agent | `make gke-down` (you type `yes`): releases, `terraform destroy`, leftover check | | every count 0 |
| 18 | you | Delete the project; check `DELETE_REQUESTED` | step 18 above | |
| 19 | you | Local clean-up as after the first run: `terraform.tfstate*`, `~/.kube/gke_gcloud_auth_plugin_cache`, `gcloud auth application-default revoke`, the test account's login, `gcloud config configurations delete milk10k` | [Teardown](#teardown) item 6 | |

**Second session (2026-12-03): measured.** T0 = 07:07:45 UTC (start of the apply).

| What | Result |
|---|---|
| Pre-T0 Jenkins | catch-up build #21 on the pushed commit, 66.3 s, UNSTABLE (stage `GKE deploy` skipped); Jenkins stopped again |
| Plan, apply | 22 to add, 0 change, 0 destroy; apply 10 min 39 s (cluster 8 min 29 s, node pool 1 min 38 s, the four CI resources 6–17 s each) |
| Manual first release | push 52 s; model upload 487 s (2.8 MiB/s: this network was slower than on 30 Nov); `make gke-deploy` 112 s to 3/3 Ready, three "sha256 check passed: 18 files" |
| `make gke-ci-rbac` | Role and RoleBinding applied; 12 of 14 checks as planned. Two checks of the script were wrong, not the rights: `can-i create pods/portforward` reads as "a pod named portforward" (rechecked with `--subresource=portforward`: yes; `--subresource=log`: yes; `--subresource=exec`: no), and the ServiceMonitor check said no because this cluster had no monitoring CRD (skipped on purpose). Fixed afterwards (offline): subresources are checked with `--subresource`, and the ServiceMonitor check is skipped with "skipped: no ServiceMonitor CRD" when the CRD is missing; the last line gives the counts; not rerun against a cluster, covered by offline tests with a kubectl stand-in that parses like the real one |
| `make gke-ci-token` | token written, identity checked (tokeninfo named the CI service account) |
| `make gke-ci-preflight` | passed with the real token: pods in `milk10k` readable, `kube-system` Forbidden, test tag pushed; **0 retries** (IAM had about 29 minutes since the apply) |
| Build #22, `DEPLOY_GKE=true` | started 07:50:46, prompt 07:51:58 (72 s); approved 08:05:10 (13 min 12 s later, close to the 15-minute limit: the prompt is only a small pause icon); token check ok (about 59 min left); push of `22-881d700` 40.4 s; `helm upgrade` and rollout 4 min 36 s (three Pods replaced one at a time, each copying the model again); smoke 4/4 and parity max abs diff 2.55e-04 on a GKE Pod in 26.4 s; clean-up ran; build UNSTABLE (the Kubernetes stage, minikube stopped) with `GKE deploy` green; whole build 20 min 9 s |
| Console of build #22 | none of the values was printed: project, control-plane endpoint, registry path, bucket, CI e-mail, owner e-mail and token 0 times each (counted with the real values; the one IPv4-looking string was a package version). Jenkins' own `****` masking was therefore **not measured**. `gke_ci.sh`'s mask printed the project as `<project>` in one Pod line |
| Cluster afterwards | 3/3 Pods on `milk10k-api:22-881d700`, Helm revision 2 ("Upgrade complete") from Jenkins; the control plane accepted Jenkins' traffic (same public IP as the laptop) and the push through the host's Docker daemon worked |
| Build #23, `DEPLOY_GKE=true` | prompt after about 1 minute (08:34:53) then "Rejected by admin" (Abort): ABORTED, nothing pushed or deployed, clean-up ran |
| Model bucket before the teardown | 19 objects (manifest + 18 files), measured at 08:59:40Z by listing the bucket, before `make gke-down` and the project deletion |
| Teardown | `make gke-ci-token-clean`; IP checked; `make gke-down` (owner typed yes): `ci-token-clean --all`, release uninstalled ("kps: release: not found": expected, the monitoring stack was skipped), **22 destroyed**, kube context, cluster and user entries and the Docker helper removed, leftover check 0 for all 10 lists; project deleted by the owner: `DELETE_REQUESTED` at 09:13Z, about **T0 + 2 h 06 min** (billed time; the real cost comes from the bill) |
| Jenkins after the teardown | restarted with the empty `ci/secrets/gke` (8 missing-file warnings in its log, credentials empty); build #24 with `DEPLOY_GKE=true` stopped at `check-static` ("static values empty") before any prompt: FAILURE, as designed; Jenkins stopped again |
| Local clean-up | Terraform state, plan and `terraform.tfvars` removed; auth plugin cache removed; two local image tags with a registry path removed (one left from 30 Nov: `make gke-push` tags the local image and does not untag it); Docker config backup removed; owner revoked the test account and the Application Default Credentials and deleted the configuration `milk10k` |

**Screenshots of the second session** (`PS1='$ '` and `export CLOUDSDK_ACTIVE_CONFIG_NAME=milk10k GKE_PROJECT=…` in
the terminal first; none may show a project ID, e-mail, IP or registry path):

| File in `docs/images/` | What and how |
|---|---|
| `gke-ci-approval.png` | Jenkins, the build's Pipeline Overview while `GKE deploy` waits: the prompt "Deploy milk10k-api:<build>-<sha7> to GKE?" with **Deploy to GKE** / **Abort** (taken: the prompt of build #22, the build that deployed) |
| `gke-ci-stages.png` | The finished build's Pipeline Overview: `GKE deploy` green, `Kubernetes` UNSTABLE (minikube stopped on purpose) |
| `gke-ci-console.png` | The stage's console lines `gke-ci: token ok …`, `pushed milk10k-api:<tag>`, `deployed …`, smoke, parity, `smoke and parity passed on GKE …`, as a filtered excerpt shown with `cat` (in the second session none of the credential values was printed in the console; Jenkins' `****` masking was not measured) |
| `gke-ci-pods.png` | `kubectl --context milk10k-gke -n milk10k get pods -o custom-columns='NAME:.metadata.name,READY:.status.containerStatuses[0].ready,IMAGE:.spec.containers[0].image' \| sed -E 's#[^[:space:]]*/(milk10k-api:)#\1#'`: 3 Pods on the build's tag, the image shown as `milk10k-api:<tag>` only |
| `gke-ci-image.png` | `gcloud artifacts docker images list "us-central1-docker.pkg.dev/$GKE_PROJECT/milk10k/milk10k-api" --include-tags --format='table(package.basename(),tags,createTime)' --configuration=milk10k --project="$GKE_PROJECT" 2>/dev/null`: the build's tag (and the preflight tag) |

## Teardown

`make gke-down` does, in this order:

1. `helm uninstall` of the API and of kube-prometheus-stack, through the cluster: a load balancer or disk created by
   Kubernetes is not in the Terraform state and would survive `terraform destroy` (and stay billed).
2. Waits until no forwarding rule is left in the project.
3. `terraform destroy` (asks for `yes`): cluster, node pool, registry with its images, **bucket with the model**,
   service account, bindings, budget.
4. Cleans the local machine and runs the leftover check. The kube context `milk10k-gke` is removed together with the
   cluster and user entries it names (read from the context, kept if another context still uses them); the Docker
   credential helper line for the registry host that `gcloud auth configure-docker` wrote is removed by parsing and
   rewriting `config.json` as JSON, after a copy of the original in `~/.local/state/milk10k/` (owner-only). If the cluster
   cannot be reached (for example your IP changed), step 1 is skipped after a 30-second check, and the script says so;
   steps 3 and 4 still run, and a failed destroy is reported at the end, after the leftover check.

**Leftover check, also without the state** (state lost, or anything created by hand):

```bash
export CLOUDSDK_ACTIVE_CONFIG_NAME=milk10k GKE_PROJECT=<project id>
make gke-leftovers
```

It lists, by project: GKE clusters, VM instances, disks, snapshots, forwarding rules, target pools, backend services,
external IP addresses, registries in the region and buckets. A list that fails counts as a failure, never as zero.
Anything listed is removed with the matching `gcloud … delete`, or by step 5.

5. **Last guarantee: delete the project.** `gcloud projects delete "$GKE_PROJECT" --configuration=milk10k` shuts it down
   at once (billing and all resources stop) and removes it after 30 days. Check:
   `gcloud projects describe "$GKE_PROJECT" --configuration=milk10k --format="value(lifecycleState)"` →
   `DELETE_REQUESTED`; `make gke-leftovers` then says so.
6. Local clean-up once the above is confirmed (`make gke-down` already did the first three of these when it ran):
   - the kube entries: read the names first with
     `kubectl config view -o 'jsonpath={.contexts[?(@.name=="milk10k-gke")].context}'`, then
     `kubectl config delete-context milk10k-gke`, `kubectl config delete-cluster <cluster>` and
     `kubectl config delete-user <user>` (names as printed; they are usually `gke_<project id>_us-central1-a_milk10k`);
   - the Docker credential helper that `gcloud auth configure-docker` wrote: the `us-central1-docker.pkg.dev` line under
     `credHelpers` in `~/.docker/config.json` (leave every other line; edit it in an editor and keep it valid JSON, or
     let `make gke-down` do it, which keeps a copy);
   - `rm deploy/terraform/terraform.tfstate*`;
   - `gcloud auth application-default revoke` (machine-wide: it also ends any older ADC login on this machine),
     `gcloud config configurations activate default` and `gcloud config configurations delete milk10k`.
7. **The console budget stays.** The one made by hand in step 2 (all projects) is not removed by `terraform destroy` or
   by deleting the project. Delete it in Billing → Budgets & alerts, or leave it: it is free. The budget made by
   Terraform is destroyed with the rest and its alerts end.
