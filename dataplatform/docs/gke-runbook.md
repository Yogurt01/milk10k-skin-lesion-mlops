# GKE runbook: the new project, the kept resources, the images and the transfer

Steps before the first cluster session of the GKE block ([gke-design.md](gke-design.md)), in order. Steps 1-11 have been run once; what each created and the measured results are in the cost log [gke-sessions.md](gke-sessions.md). Steps marked **(by hand)** are done in the console or need a decision.

Each step says how to check it. Values that identify the account (project id, billing account, your address) go only into `dataplatform/.env` (mode 600) and the gitignored `terraform.tfvars` files, never into the repository.

| Step | What | Who |
|---|---|---|
| 1 | gcloud configuration and login | by hand |
| 2 | project and billing link | by hand |
| 3 | budget USD 100 | by hand, console |
| 4 | trial end date | by hand, console |
| 5 | first two APIs | command |
| 6 | quotas, node plan | command, then a decision |
| 7 | Terraform base root | command |
| 8 | service accounts without keys | command (check) |
| 9 | images with Cloud Build | command |
| 10 | Storage Transfer job | command |
| 11 | leftover check | command, after each session |
| 12 | session pre-flight | command, at the start of every session |

Tools on the laptop: gcloud 593.0.0, Terraform 1.17.2 (the roots accept `>= 1.17.0`), Helm and kubectl. During the cloud steps no Compose stack runs.

## 1. gcloud configuration (by hand)

A configuration of its own keeps this project apart from any other account or project on the laptop.

```bash
gcloud config configurations create milk10k-data
gcloud auth login
export CLOUDSDK_ACTIVE_CONFIG_NAME=milk10k-data   # in every shell of the block
```

Check: `gcloud config configurations list` shows `milk10k-data` as active.

## 2. Project and billing (by hand)

Pick a project id without personal details and write it in `dataplatform/.env` as `GKE_PROJECT`. Then:

```bash
gcloud projects create "$GKE_PROJECT" --name="milk10k data platform"
gcloud billing accounts list                      # the trial billing account
gcloud billing projects link "$GKE_PROJECT" --billing-account="<billing account id>"
gcloud config set project "$GKE_PROJECT"
gcloud config set compute/region us-central1
gcloud config set compute/zone us-central1-a
gcloud auth application-default login             # for Terraform
gcloud auth application-default set-quota-project "$GKE_PROJECT"
```

Check: `gcloud billing projects describe "$GKE_PROJECT"` shows `billingEnabled: true`.

## 3. Budget (by hand, console)

Billing → Budgets & alerts → Create budget:

- **Scope:** this project only; all services.
- **Credits:** clear every credit type, so the budget follows the gross cost and not the cost after the trial credit.
- **Amount:** USD 100, monthly.
- **Alerts:** actual cost at 25 %, 50 %, 90 % and 100 %, and forecasted cost at 100 %; e-mail to billing admins and users.

It is made in the console, not in Terraform, so no `terraform destroy` can remove it. It goes when the project is deleted.

Check: the budget list shows it with 0 % spent.

## 4. Trial end date (by hand, console)

Billing → Overview shows when the trial credit ends. Write the date in your notes and in the cost log (`docs/gke-sessions.md`, created at session 1). The last session ends at least 7 days before it.

## 5. First APIs

Terraform enables the rest; these two let it do so.

```bash
gcloud services enable serviceusage.googleapis.com cloudresourcemanager.googleapis.com
```

Check: `gcloud services list --enabled` lists both.

## 6. Quotas and the node plan

Read the limits of the new project:

```bash
gcloud compute regions describe us-central1 --flatten=quotas \
  --format="table(quotas.metric,quotas.limit,quotas.usage)" | grep -E "^(CPUS|SSD_TOTAL_GB|IN_USE_ADDRESSES|PREEMPTIBLE_CPUS) "
gcloud compute project-info describe --flatten=quotas \
  --format="table(quotas.metric,quotas.limit)" | grep -E "^CPUS_ALL_REGIONS "
```

Pick `node_plan` for `deploy/terraform/cluster/terraform.tfvars` from the smaller of `CPUS` (us-central1) and `CPUS_ALL_REGIONS` (by hand):

| vCPU quota | `node_plan` | Nodes | What changes |
|---|---|---|---|
| 12 or more | `full` | core 2 × e2-standard-4, batch 0-1 × e2-standard-4 Spot | nothing; uses the whole quota at its peak |
| 8-11 | `reduced` | core 2 × e2-standard-4 | no Spot pool; the full-set jobs run with fewer executors on `core` |
| 4-7 | `minimal` | core 2 × e2-standard-2 | one stack per session (batch, stream and orchestration never together); slower full-set jobs |
| under 4 | none | | ask for a quota increase (IAM & Admin → Quotas) before session 1 |

Quota left during an upgrade is not needed: both pools upgrade with `max_surge = 0` (no added node), and the cluster carries a maintenance exclusion with no minor or node upgrades for `session_hours` (8 by default) from the apply.

Disks:

- `SSD_TOTAL_GB` of 200 or more: keep `boot_disk_type = "pd-balanced"` (3 × 50 GB boot disks plus about 35 GB of session volumes).
- Below 200: set `boot_disk_type = "pd-standard"`.

`IN_USE_ADDRESSES` must be at least 3 (one per node).

## 7. Terraform base root

```bash
cd dataplatform/deploy/terraform/base
cp terraform.tfvars.example terraform.tfvars    # fill in project_id (gitignored)
terraform init
terraform plan -out=base.plan
terraform apply base.plan
```

Check: `terraform output` lists the registry, the two buckets, the catalog disk and three service accounts.

It creates:

- the APIs;
- the repository `milk10k-data`, with immutable tags;
- the buckets `<project>-dp-landing` and `<project>-dp-lake`: private, no soft delete, Cloud Build uploads deleted after 7 days;
- the 10 GiB disk `dp-catalog`;
- three service accounts with their roles.

Then copy `terraform.tfstate` and `terraform.tfvars` under `DP_DATA_DIR` (outside the repository).

`allow_bucket_destroy` stays `false` until the end of the block.

## 8. Service accounts without keys

| Account | Roles | Used by |
|---|---|---|
| `dp-nodes` | `roles/container.defaultNodeServiceAccount`; Artifact Registry reader on `milk10k-data` | the node pools |
| `dp-lake-jobs` | object admin on the lake bucket, object viewer on the landing bucket | Kubernetes ServiceAccount `batch/lake-jobs` through Workload Identity (the binding is in the cluster root) |
| `dp-cloud-build` | Artifact Registry writer on `milk10k-data`, object viewer on the landing bucket (its source upload), log writer | `make cloud-build` |
| STS service agent (Google-managed) | `roles/storage.legacyBucketWriter` and `roles/storage.objectViewer` on the landing bucket (the Cloud Storage sink roles of the STS docs) | the transfer job |

No account has a key. Check:

```bash
for sa in dp-nodes dp-lake-jobs dp-cloud-build; do
  gcloud iam service-accounts keys list --iam-account="$sa@$GKE_PROJECT.iam.gserviceaccount.com" --managed-by=user
done
```

Each list must be empty.

## 9. Images with Cloud Build

The four images (Spark runtime, Flink, Feast, Airflow with the Kubernetes provider) are built by Cloud Build from the committed `phase2` tree. Nothing is pushed from the laptop.

```bash
make -C dataplatform cloud-build-check   # offline check of cloudbuild/*.yaml
make -C dataplatform cloud-build-files   # the upload: 81 files, about 0.5 MB (.gcloudignore)
make -C dataplatform cloud-build         # IMAGES="spark flink feast airflow" by default
```

How it runs:

- **Tags:** each image is tagged with HEAD's short sha. The make target refuses a tree with uncommitted changes.
- **Upload:** the source upload goes to `gs://<project>-dp-landing/cloud-build-source/`, so Cloud Build creates no bucket of its own.
- **Account and logs:** builds run as `dp-cloud-build` and log to Cloud Logging only.
- **Immutable tags:** the repository's tags cannot be overwritten, so a second build of the same commit fails at the push. A rebuild needs a new commit.

Check: `gcloud artifacts docker images list us-central1-docker.pkg.dev/$GKE_PROJECT/milk10k-data --include-tags` lists the four tags.

Machine and cost:

- **Machine:** the default pool, `e2-standard-2` (2 vCPU, 8 GB). On the laptop each build raised the memory in use by 143-351 MiB, and the largest image is about 1.9 GB unpacked.
- **Free tier:** "Each billing account comes with 2,500 free build-minutes per month", for `e2-standard-2` in the default pool (<https://cloud.google.com/build/pricing>). Beyond it, $0.006 per minute. `e2-highcpu-8` costs $0.0156 per minute and has no free tier.
- **Disk:** the first 100 GB of build disk are free.
- **Time (measured):** Spark 136 s, Flink 159 s, Feast 119 s, Airflow 47 s, so about 8 build-minutes for the set (two failed Airflow attempts added about 1 minute). That is far inside the free 2,500 minutes.
- **Airflow with buildx:** with the classic step, the build host's Docker daemon failed twice to unpack a layer of the pinned `apache/airflow` base ("failed to register layer … invalid tar header"); all its layers are plain gzip and the same base builds locally. `cloudbuild/airflow.yaml` therefore runs a pinned `docker` CLI image with a pinned `moby/buildkit` builder (docker-container driver). BuildKit pulls, unpacks, builds and pushes the image itself, with the registry login taken from the build's service-account token. The base digest is unchanged. The image is pushed as an index that also carries BuildKit's provenance attestation.
- **Storage:** Artifact Registry charges about $0.10 per GiB-month above the free 0.5 GiB. Pulls within `us-central1` are free (<https://cloud.google.com/artifact-registry/pricing>). The four images are about 3.0 GB compressed: 1.089 + 0.641 + 0.913 + 0.327 GB in the registry, as the local builds predicted.

## 10. Storage Transfer job (the snapshot)

What moves:

- `snapshots/ISIC_images.zip`: 114,077,787,431 bytes;
- `snapshots/ISIC_metadata.parquet`: 8,085,391 bytes.

Both come from the public `isic-archive` bucket ([data-plan.md](data-plan.md) §2.1, §4). STS copies them straight into the landing bucket; nothing passes through the laptop.

1. Record the source state first: `manifest.full.json` with the HEAD values of both files. That is the size, ETag, the `x-amz-checksum-*` headers and Last-Modified (data-plan §4). The source returns `x-amz-checksum-crc32` (COMPOSITE for the zip, FULL_OBJECT for the parquet), not `crc64nvme`. The parquet's ETag has no part suffix, so it is its MD5. Keep the manifest under `DP_DATA_DIR`, not in the repository.

2. Write the URL list. The header is `TsvHttpData-1.0`; each row holds a URL and its size in bytes, separated by a tab. STS accepted the list without the MD5 column: it found both objects and 114,085,872,822 bytes, the sum of the two sizes.

   ```text
   TsvHttpData-1.0
   https://isic-archive.s3.amazonaws.com/snapshots/ISIC_images.zip	114077787431
   https://isic-archive.s3.amazonaws.com/snapshots/ISIC_metadata.parquet	8085391
   ```

3. Put the list in the landing bucket and create a one-time job through the Storage Transfer API. gcloud cannot do this step: `gcloud transfer jobs create gs://…` reads a `gs://` source as a bucket folder to copy, not as a URL list. The API's `httpDataSource.listUrl` takes the private `gs://` path, which the STS agent reads with its bucket roles (step 8). No signed URL is needed.

   ```bash
   gcloud storage cp url-list.tsv "gs://$GKE_PROJECT-dp-landing/sts/url-list.tsv"
   cat > job.json <<EOF
   {"projectId": "$GKE_PROJECT", "name": "transferJobs/isic-snapshot", "status": "ENABLED",
    "description": "ISIC archive snapshot (CC BY-NC, non-commercial)",
    "transferSpec": {"httpDataSource": {"listUrl": "gs://$GKE_PROJECT-dp-landing/sts/url-list.tsv"},
                     "gcsDataSink": {"bucketName": "$GKE_PROJECT-dp-landing"},
                     "transferOptions": {"overwriteWhen": "DIFFERENT"}},
    "loggingConfig": {"logActions": ["COPY"], "logActionStates": ["SUCCEEDED", "FAILED"]}}
   EOF
   (umask 077; gcloud auth print-access-token | sed 's/^/Authorization: Bearer /' > sts.header)   # never on the command line
   curl -sS -H @sts.header -H "Content-Type: application/json" -d @job.json \
     https://storagetransfer.googleapis.com/v1/transferJobs
   curl -sS -H @sts.header -H "Content-Type: application/json" -d "{\"projectId\": \"$GKE_PROJECT\"}" \
     https://storagetransfer.googleapis.com/v1/transferJobs/isic-snapshot:run
   rm sts.header job.json
   ```

   A job without a schedule does not start by itself; `:run` starts it once.

   - **Access:** the job is refused (400, no `storage.buckets.get`) when the agent has only object roles on the bucket. The two roles of step 8 are enough.
   - **Prefix:** STS names each object after the URL's host and path, so the objects land under `isic-archive.s3.amazonaws.com/snapshots/` in the landing bucket. The unpack job reads that prefix.

4. Watch it:

   ```bash
   gcloud transfer operations list --job-names=isic-snapshot
   gcloud transfer operations monitor <operation name>
   ```

   Measured: the whole job took 65 min (29.2 MB/s on average, 0 failures); the parquet arrived in seconds. STS needs no laptop meanwhile.

5. Check sizes against the manifest:

   ```bash
   gcloud storage ls -l "gs://$GKE_PROJECT-dp-landing/isic-archive.s3.amazonaws.com/snapshots/"
   ```

   Both sizes must equal the manifest. For the parquet, the object's MD5 must also equal the source ETag (single-part, so an MD5); the zip's multipart ETag is no MD5. The per-member CRC-32 check runs in the unpack job (data-plan §4).

Fallback (by hand, only if the job fails twice): the GCE VM of data-plan §4 A, deleted afterwards, then the leftover check.

## 11. Leftover check (after each session)

```bash
make -C dataplatform gke-leftover-check
```

It lists every billable resource type of the project with gcloud: clusters, VM instances, disks, snapshots, images, addresses, load balancer parts, routers and NAT, VPN tunnels, buckets, repositories, running Cloud Build builds and transfer operations, Filestore, Cloud SQL and Memorystore. It also lists enabled APIs outside the plan. It reads the project, not the Terraform state.

- **Clean** (exit 0): only the disk `dp-catalog`, the two buckets and the repository.
- **Leftover** (exit 1): anything else. Delete it, then run the check again.
- **Incomplete** (exit 2): a call failed. Run it again.

Run it after the base apply too: the result must be clean. Then write the result in the cost log.

## 12. Session pre-flight (start of every session)

Before any command of a session:

```bash
export CLOUDSDK_ACTIVE_CONFIG_NAME=milk10k-data
export GKE_PROJECT="$(sed -n 's/^GKE_PROJECT=//p' dataplatform/.env)"
gcloud config get core/project                        # must equal GKE_PROJECT
gcloud billing projects describe "$GKE_PROJECT" --format='value(billingEnabled)'   # True
```

Then refresh `admin_cidrs` in `deploy/terraform/cluster/terraform.tfvars`: the laptop's public IPv4 as `/32`, because a home address can change between sessions and the cluster's control plane accepts only these ranges (authorized networks in the cluster root). Google's DNS answers with the address the request comes from:

```bash
dig -4 +short TXT o-o.myaddr.l.google.com @ns1.google.com   # write it as ["<address>/32"]; do not paste it anywhere else
```

## End of the block

```bash
cd dataplatform/deploy/terraform/base
# set allow_bucket_destroy = true in terraform.tfvars, then
terraform apply      # the buckets may now be destroyed with their objects
terraform destroy
```

Request a refund of the prepayment balance in Google Payments, after all cloud evidence is collected. Then delete the project:

```bash
gcloud projects delete "$GKE_PROJECT"
```

The budget goes with the project.
