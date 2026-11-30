# Cloud: the API and its monitoring on GKE, provisioned with Terraform

> **Research model, not a medical device.** Model weights: CC BY-NC 4.0, MILK study team, non-commercial use only.
> They are never in the image or in git; during the test they sit in a private bucket that is deleted with everything
> else.

This folder runs the same Helm chart as the local cluster ([`k8s/`](../k8s/README.md)) on a short-lived Google
Kubernetes Engine cluster: the API with 3 replicas, Prometheus and Grafana from kube-prometheus-stack, the image in
Artifact Registry and the model package in Cloud Storage. Terraform creates and destroys the cloud resources; the
whole test is meant to run for a few hours and then be removed, project included.

**Status (November 2026): prepared and checked offline; the account is set up (steps 1–7), nothing billable exists yet.**
Every check that needs no account passed (see [Offline checks](#offline-checks)); everything marked **[verify]** below
is a figure or a behaviour that only the run can confirm.

| File | What it is |
|---|---|
| [`terraform/versions.tf`](terraform/versions.tf) | Terraform and google provider pins, local state, provider settings |
| [`terraform/variables.tf`](terraform/variables.tf) | Inputs with checks (no world-open network, zonal location) |
| [`terraform/main.tf`](terraform/main.tf) | APIs, registry, private model bucket, node identity, Workload Identity, cluster, node pool |
| [`terraform/budget.tf`](terraform/budget.tf) | Budget alert on the project |
| [`terraform/outputs.tf`](terraform/outputs.tf) | Registry path, bucket name, cluster name (read by `scripts/gke.sh`) |
| [`terraform/terraform.tfvars.example`](terraform/terraform.tfvars.example) | Template of `terraform.tfvars` (gitignored: project and billing IDs, your IP) |
| [`terraform/.terraform.lock.hcl`](terraform/.terraform.lock.hcl) | Provider hashes, committed so every init installs the same build |
| [`terraform/.tflint.hcl`](terraform/.tflint.hcl) | tflint with the Google ruleset (static rules only) |
| [`../k8s/values-gke.yaml`](../k8s/values-gke.yaml) | Chart values for GKE: image from the registry, model from the bucket, 1.5 CPU per Pod |
| [`../k8s/monitoring/values-kps-gke.yaml`](../k8s/monitoring/values-kps-gke.yaml) | The one monitoring change for GKE (kube-dns instead of CoreDNS) |
| [`../scripts/gke.sh`](../scripts/gke.sh) | The steps behind `make gke-*` (explicit kube context and project on every call) |

## What gets created

| Resource | Why | Cost while it exists |
|---|---|---|
| GKE Standard cluster, **zonal** (`us-central1-a`) | Control plane | $0.10/h management fee, covered by the GKE free tier (one zonal or Autopilot cluster per billing account) |
| Node pool: **2 × e2-standard-4** (8 vCPU, 32 GB), 50 GB pd-balanced each, fixed size | Runs 3 API Pods + monitoring | 2 × $0.134/h + disks |
| Artifact Registry repository `milk10k` (Docker, immutable tags) | The API image (about 640 MB) | 0.5 GB free, then $0.10/GB-month: cents |
| Cloud Storage bucket `<project>-milk10k-model`, **private** | The model package (1.4 GB) for the Pods | cents per month |
| Service account for the nodes (log/metric writer, registry reader) | Instead of the Compute Engine default account (Editor) | free |
| Workload Identity binding: the API's Kubernetes ServiceAccount may read the bucket | No key file anywhere | free |
| Budget with alerts at 25 / 50 / 90 / 100 % and on the forecast | Early warning (a budget never stops spending) | free |
| Created by Kubernetes, not Terraform: a load balancer only while the API is exposed | The outside-the-cluster check | $0.025/h |

## Design choices

| Topic | Choice | Why |
|---|---|---|
| Mode | **Standard, zonal**, fixed node count, upgrade surge 0 | The free tier covers a zonal cluster's fee; nodes and quota use are predictable; node-exporter (host metrics) is allowed. Autopilot rejects node-exporter (host network, host PID, host paths) and sizes its own nodes. A surge node during an upgrade would be a 9th vCPU |
| Size | 8 vCPU (2 × e2-standard-4): the smallest shape that runs 3 replicas and the monitoring, inside the quotas read in step 6 (`CPUS_ALL_REGIONS` 12 in this account) | 3 Pods at the chart's 3 CPU would need 9 vCPU, more than two nodes offer (three nodes would be 12 vCPU, the whole all-regions limit, and about $0.40/h); on GKE each Pod requests **1.5 CPU** (limit 2) and runs **2 ONNX Runtime threads**, memory unchanged (2.5 GiB). Estimated latency about 1.0 s per lesion **[verify]** |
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
(gcloud-compute.com, updated 2026-11-22) **[verify]**; the GKE fee, free tier, load balancer and registry prices
from Google's pricing pages; disk and external IP prices could not be read (assumed small) **[verify]**.

| Item | Per hour |
|---|---:|
| 2 × e2-standard-4 | $0.268 |
| 2 × 50 GB pd-balanced boot disk | about $0.014 **[verify]** |
| 2 node external IPv4 addresses | about $0.01 **[verify]** |
| Cluster management fee ($0.10/h) | $0 (free tier credit) |
| Load balancer forwarding rule, only while exposed | $0.025 |
| Registry and bucket (a few GB) | under $0.001 |
| **Total** | **about $0.29/h, $0.32/h with the load balancer** |

| How long | Cost |
|---|---:|
| One test session (about 3 hours up) | about $1–2 |
| A day left running | about $7–8 |
| **Forgotten for 30 days** | **about $210–230**. On a Free Trial that was never upgraded, the $300 credit would run out after about 39 days; then Google stops the resources and nothing is charged to the card. On an upgraded (paid) account the card is charged after the credit. |

Alternatives priced the same way: the same nodes on Spot about $0.18/h (can be preempted during the demo);
Autopilot with the same Pod requests about $0.26–0.29/h **[verify]**; a regional cluster with one node per zone
about $0.51/h (12 vCPU, the whole all-regions limit, and the fee is not covered).

**Check the estimate against the bill (the cost note stays here until the run's real cost is known).** The next day, take
`gke-cost.png`: Billing → Reports for the project, grouped by SKU (no billing account ID, e-mail or project ID in the
shot), and compare it with the table above. The budget page's **amount spent** must also be above 0, otherwise the
alert never fires. The budget e-mails lag by about a day.

## Quotas and other risks

- **CPU quota.** Measured in this account (step 6, 2026-11-29, usage 0): `CPUS` 32 in us-central1 and
  `CPUS_ALL_REGIONS` 12 in total. These are the values of this account, not a rule for every trial: the step stays a
  measurement, and with less than 8 CPUs you stop (upgrading the account is the owner's decision). 2 × e2-standard-4 =
  8 vCPU fits with 4 to spare; the design is not resized for that (cost and the 1.5 CPU per Pod stay as designed), and
  no other VM may run in the project meanwhile.
- **SSD quota.** Measured 250 GB. pd-balanced disks count as SSD: 2 × 50 GB = 100 GB (the default pool's temporary
  disk is pd-standard). **In-use IP addresses:** measured 4; 2 nodes + 1 load balancer = 3.
- **Scheduling.** About 6.4 vCPU are left for Pods after GKE's own Pods **[verify]**; the API needs 3 × 1.5 and
  monitoring about 0.45. A rollout replaces one Pod at a time (no extra Pod).
- **Default node pool warning.** `terraform validate` warns that `remove_default_node_pool` is deprecated for clusters
  from GKE 1.36.4-gke.1469000 on. The replacement (no default pool at all) fails on older versions, and the default
  version of the release channel can only be read with the account, so the setting that works on every version stays;
  step 8 checks the version **[verify]**.
- **Workload Identity without a mounted token.** The Pods mount no ServiceAccount token; the GKE metadata server is
  expected to answer the init container without one **[verify]** (if not: `serviceAccount` automount for the init
  container only).
- **Init image as non-root.** The Google Cloud CLI image runs as root by default; here it runs as uid 10001 with a
  read-only root and its configuration in a memory volume **[verify]**.
- **Cost.** A cluster that is not torn down keeps costing about $7 a day. The budget alerts warn; only the teardown stops it.
- **Credentials on this machine.** gcloud may already hold another login. Every gcloud call here runs in a dedicated
  configuration (`milk10k`) with an explicit `--project`, and every kubectl/Helm call names the context `milk10k-gke`.

## Offline checks

None of these needs a Google Cloud account; they were run before the first apply (November 2026).

| Check | Command | Result |
|---|---|---|
| Format, provider install, validation, lint | `make tf-check` | passed (Terraform 1.17.2, google provider 8.12.0, tflint 0.66.0 + Google ruleset 0.41.0); one deprecation warning (see above) |
| The checks can fail | an unformatted file and an invalid machine type in a copy | `fmt -check` exit 3, tflint exit 2 |
| Chart with the GKE values, schema check | `make gke-render` | 4 objects (ServiceAccount, Service, Deployment, ServiceMonitor), rendered twice (ClusterIP and LoadBalancer): kubeconform counts 8 resources in 2 files, 6 valid against the Kubernetes v1.34.12 schemas (newest published for kubeconform), 2 skipped (the ServiceMonitor is a CRD with no published schema), 0 invalid |
| Monitoring with the GKE overlay | `helm template` of the pinned chart with both values files | renders; only the CoreDNS objects are gone; kubeconform: no invalid object |
| Local renders unchanged | `helm template` of 7 local combinations before and after the GKE additions | byte-identical |
| Chart guards and Terraform safety settings | `pytest tests/test_gke_config.py` | 16 passed: no hostPath on GKE, fetch before sha256 check, LoadBalancer without ranges or with `0.0.0.0/0` refused, private bucket with `force_destroy`, budget without credits, placeholders only |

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
repository on your go. Times are estimates **[verify]**.

| # | Who | Step | Command or place | Time | Cost |
|---:|---|---|---|---|---|
| 1 | you | Register the Free Trial; note the billing account's **currency** | console.cloud.google.com | 10 min | $0 |
| 2 | you | **Budget first**: Billing → Budgets & alerts → create; all projects, all services; about 10 USD **in the billing account's currency** (this run: 250,000 VND, an approximate rate **[verify]**); thresholds 25 / 50 / 90 / 100 %, all on actual spend; in the **Savings** group (Savings programs, Other savings; all ticked by default) untick every box so the alert follows the gross cost | console, see [the details](#steps-17-in-detail) | 5 min | $0 |
| 3 | you | A project only for this test, **created in the console** (the gcloud login of step 4 comes after it), linked to the billing account | console: project picker → New project; check the link under Billing → My projects | 5 min | $0 |
| 4 | you | Own gcloud configuration and logins, in a **separate terminal** (never with `!` inside Claude Code: the output contains your e-mail) | the five commands in [the details](#steps-17-in-detail) | 5 min | $0 |
| 5 | you | Enable the 8 APIs; `services list --enabled` then shows about 41 APIs (defaults and dependencies), not 8 | the two commands in [the details](#steps-17-in-detail) | 3 min | $0 |
| 6 | you | **Read the quotas** (a measurement, not an assumption); stop below 8 CPUs, 100 GB SSD or 3 addresses | the two commands in [the details](#steps-17-in-detail) | 2 min | $0 |
| 7 | you | `terraform.tfvars` from the example, mode 600: project ID, billing account, `admin_cidrs = ["<your IP>/32"]`, budget in the billing account's currency; **you type the values yourself in an editor** (no `echo`, no heredoc, never pasted) | `cd deploy/terraform && cp terraform.tfvars.example terraform.tfvars && chmod 600 terraform.tfvars` | 3 min | $0 |
| 8 | agent | Preflight, init, plan (review the resource count), apply; the budget is created first (the cluster depends on it, so a failing budget stops the apply before any node exists) | first `curl -4` check of your IP (see [Your IP changed](#your-ip-changed)); `gcloud container get-server-config --configuration=milk10k --project="$GKE_PROJECT" --zone us-central1-a --format="value(channels)"` (the version question above); `make gke-preflight tf-init tf-plan`, then `make tf-apply`; **set the phone alarm for 3 hours later** | 10–15 min | from here on about $0.29/h |
| 9 | agent | Cluster access; second plan must show no changes | `make gke-credentials` (`kubectl --context milk10k-gke get nodes`), `make tf-plan` → "No changes" | 3 min | |
| 10 | agent | Image to the registry | `make gke-registry-login gke-push TAG=<tag>` | 5–15 min (upload speed) | |
| 11 | agent | Model package to the private bucket | `make gke-model-upload` | 5–20 min (1.4 GB upload) | |
| 12 | agent | Prometheus + Grafana | `make gke-monitoring` | 5 min | |
| 13 | agent | API, 3 replicas; each Pod logs its sha256 check | `make gke-deploy TAG=<tag>` | 5–10 min | |
| 14 | agent | Smoke test and sample-lesion parity through a port-forward | `make gke-test` | 2 min | |
| 15 | agent | Outside the cluster: load balancer for your IP only, `curl /health`; no Ingress NGINX; then remove the load balancer | `make gke-expose CIDR=<your IP>/32`, `kubectl --context milk10k-gke get pods -A -l app.kubernetes.io/name=ingress-nginx` (empty), `make gke-unexpose` | 5 min | +$0.025/h |
| 16 | agent + you | Grafana and Prometheus by port-forward; you take the screenshots | `kubectl --context milk10k-gke -n monitoring port-forward --address 127.0.0.1 svc/kps-grafana 13000:80` (user admin, password in `k8s/secrets/grafana-admin-password`), Prometheus on 19090 as in `k8s/` | 20 min | |
| 17 | agent | **Teardown** (next section) | `make gke-down` | 15–20 min | stops the cost |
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
billing account's currency, about 10 USD (this run: 250,000 VND, at an approximate rate **[verify]**). Thresholds 25, 50,
90 and 100 %, all on actual spend; e-mail to billing admins and users.
*Check on the next day:* the budget page must show an **amount spent** above 0 once the cluster has run; at 0 the
credits are still being subtracted and the alert would never fire.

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

**5. APIs** (the eight of `locals.apis` in `terraform/main.tf`):

```bash
gcloud services enable artifactregistry.googleapis.com billingbudgets.googleapis.com cloudresourcemanager.googleapis.com compute.googleapis.com container.googleapis.com iam.googleapis.com serviceusage.googleapis.com storage.googleapis.com --configuration=milk10k --project=<project id>
gcloud services list --enabled --configuration=milk10k --project=<project id>
```

The list shows about 41 APIs: the eight plus the defaults of a new project and their dependencies. The screenshot
`gke-apis.png` must be filtered to the relevant names.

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

### Screenshots (you take them; check each for secrets before committing)

Run every command with `$GKE_PROJECT` instead of the literal project ID, so no screenshot shows it; do not show the
billing account ID, your e-mail, your IP or the Grafana password.

| File in `docs/images/` | What it shows | Step |
|---|---|---:|
| `gke-apis.png` | `gcloud services list --enabled --configuration=milk10k --project="$GKE_PROJECT"`, **filtered** to the relevant names (the full list has about 41 lines): container, artifactregistry, storage, compute, iam | 5 |
| `gke-budget.png` | The budget page: amount and thresholds (no account ID) | 2 / 8 |
| `gke-terraform-apply.png` | End of `terraform apply`: "Apply complete! Resources: … added" | 8 |
| `gke-plan-no-changes.png` | The second plan: "No changes" | 9 |
| `gke-nodes.png` | `kubectl --context milk10k-gke get nodes`: 2 Ready | 9 |
| `gke-image.png` | The image list printed by `make gke-push` (name, tag, time) | 10 |
| `gke-verify-model.png` | `make gke-deploy` end: one "sha256 check passed: 18 files" line per Pod | 13 |
| `gke-pods.png` | `kubectl --context milk10k-gke -n milk10k get deploy,pods`: 3/3 | 13 |
| `gke-loadbalancer.png` | `make gke-expose`: external IP and `{"status":"ok"}`; the empty Ingress NGINX query | 15 |
| `gke-grafana-nodes.png` | Grafana "Node Exporter / Nodes" for a GKE node | 16 |
| `gke-grafana-pods.png` | Grafana "Kubernetes / Compute Resources / Namespace (Pods)", namespace milk10k, 3 Pods | 16 |
| `gke-grafana-api.png` | "MILK10k: API on Kubernetes" with 3 Pods (optional) | 16 |
| `gke-prom-targets.png` | Prometheus targets: `api` 3/3 up (optional) | 16 |
| `gke-teardown.png` | `make gke-down` end: every leftover count 0 | 17 |
| `gke-cost.png` | Billing → Reports, grouped by SKU, the day after the run (no account ID, e-mail or project ID) | next day |
| `gke-project-deleted.png` | `gcloud projects describe "$GKE_PROJECT" --configuration=milk10k --format="value(lifecycleState)"`: DELETE_REQUESTED | 18 |

### Evidence for the grading row "Use the cloud"

| Claim | Evidence |
|---|---|
| GKE cluster provisioned with Terraform | `terraform/`, `gke-terraform-apply.png`, `gke-plan-no-changes.png`, `gke-nodes.png` |
| API with 3 replicas on GKE (the same chart) | `k8s/values-gke.yaml`, `gke-pods.png`, `gke-verify-model.png` |
| Prometheus + Grafana via Helm on GKE | `k8s/monitoring/values-kps-gke.yaml`, `gke-grafana-nodes.png`, `gke-grafana-pods.png` |
| Image in Artifact Registry, model in Cloud Storage with Workload Identity (no key file) | `gke-image.png`, `gke-verify-model.png`, `terraform/main.tf` |
| Reachable from outside, restricted, no Ingress NGINX | `gke-loadbalancer.png` |
| Cost controlled and torn down | budget code + `gke-budget.png`, `gke-cost.png`, `gke-teardown.png`, `gke-project-deleted.png` |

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
