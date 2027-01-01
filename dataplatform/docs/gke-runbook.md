# GKE runbook: the new project, the kept resources, the images and the transfer

Steps before the first cluster session of the GKE block ([gke-design.md](gke-design.md)), in order, and the command order of sessions 2 to 5 (steps 13-15c). Steps 1-11 have been run once; what each created and the measured results are in the cost log [gke-sessions.md](gke-sessions.md). Steps marked **(by hand)** are done in the console or need a decision.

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
| 13 | session 2: sample lake, Spark Operator, Airflow DAG run | commands, one session |
| 14 | session 3: the full set on GCS (unpack, bronze, silver, lake size, the zip deleted) | commands, one session; the zip is deleted only after an explicit yes |
| 15a | session 4a: Kafka, Apicurio, Flink Operator, both Flink jobs on a replay source | commands, one session |
| 15b | session 4b: CDC from clinic-db, Feast, the sample lake | commands, one session |
| 15c | session 5: the multi-source jobs on the full set (adapters, taxonomy gate, GX, image statistics, dedup, a near-duplicate sample, gold) | commands; ran once, stopped at the image statistics |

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

**Redaction.** Every `gcloud`, `kubectl`, `terraform`, `helm` and `make` call of a session runs through `r`, which passes the command's stdout and stderr through the redaction filter (`deploy/scripts/redact.py`) and keeps its exit code. It masks the project id and number, the billing account, the laptop's address, the home path, the user and host names, e-mail addresses (service accounts too), private IPv4 addresses and access tokens. The values come from `DP_DATA_DIR/gke/redact.json` (mode 600), written once per laptop by `--init`, which prints the key names only. A pipe keeps `r` on the command that prints: `python3 $R deploy/k8s/lake | r kubectl apply -f -`.

```bash
r() { python3 deploy/scripts/redact.py -- "$@"; }       # from dataplatform/
python3 deploy/scripts/redact.py --init                 # once per laptop
```

Before any command of a session:

```bash
export CLOUDSDK_ACTIVE_CONFIG_NAME=milk10k-data
export GKE_PROJECT="$(sed -n 's/^GKE_PROJECT=//p' .env)"
r gcloud config get core/project                      # must equal <project>
r gcloud billing projects describe "$GKE_PROJECT" --format='value(billingEnabled)'   # True
```

Then refresh `admin_cidrs` in `deploy/terraform/cluster/terraform.tfvars`: the laptop's public IPv4 as `/32`, because a home address can change between sessions and the cluster's control plane accepts only these ranges (authorized networks in the cluster root). Google's DNS answers with the address the request comes from:

```bash
dig -4 +short TXT o-o.myaddr.l.google.com @ns1.google.com   # write it as ["<address>/32"]; do not paste it anywhere else
```

## 13. Session 2: sample lake, Spark Operator, Airflow DAG run

Goal: `silver-sample` COMPLETED with its output tables, and a `lake_batch` run with `feast_materialize` that succeeds on GKE. Time box: 4 h from the cluster apply; at 3.5 h stop new work, collect evidence and tear down. The times below are expectations: those marked *measured* come from session 1, the others are estimates.

### Before the session (no cluster)

1. **Sample package in the landing bucket** (once; 2,774,931,299 bytes in 10,018 files: 10,015 images, `manifest.csv`, `manifest.meta.json` and the ISIC metadata CSV; the zip is left out, no job reads it). Storage about $0.06 a month, writes about $0.05 once. Done once: 14 min at about 3.3 MB/s from the laptop; the bucket then held 10,018 objects and 2,774,931,299 bytes under `sample/`.

   ```bash
   r gcloud storage rsync -r --exclude='.*\.zip$' "$DP_DATA_DIR/isic2018_task3_train" \
     "gs://$GKE_PROJECT-dp-landing/sample/isic2018_task3_train"
   r gcloud storage du -s "gs://$GKE_PROJECT-dp-landing/sample/"     # 2774931299 (10,018 objects)
   ```

2. **Airflow image with the Kubernetes runner.** The DAGs are baked into the image, so the runner's volumes and Secrets need a new build of the committed tree (about 1 min, step 9): `r make -C dataplatform cloud-build-check`, then the Airflow build of step 9. Note its tag (`airflow:3.4.1-py3.12-<sha>`; built: `airflow:3.4.1-py3.12-6954a79`, 36 s). The Spark and Feast images are unchanged (`f1b62b8`).
3. Offline checks pass: `r make -C dataplatform test`, `r make -C dataplatform test-dags-kubernetes`, `r make -C dataplatform gke-helm-check`.

### Start order

Each step waits for the one before it. The reasons: the Secrets and ConfigMaps exist before any pod that reads them; MinIO, catalog-db and Valkey before any job; `minio-init` before a job uses the `lake` user; clinic-db before its seed, and the seed before silver (silver reads clinic-db over JDBC); the operator (it makes Role `spark-driver`) before any SparkApplication; bronze (`sample-load`) before `silver-sample`; gold (`gold-sample`) before `feast apply`, which reads every data source to validate it; `feast apply` before the DAG's `feast_materialize`; `airflow-db` before the Airflow chart.

All commands run from `dataplatform/` with the session shell set up: `CLOUDSDK_ACTIVE_CONFIG_NAME=milk10k-data`, `GKE_PROJECT` from `.env`, `KUBECONFIG="$DP_DATA_DIR/gke/kubeconfig"`, `CLOUDSDK_CORE_DISABLE_PROMPTS=1`. `R=deploy/scripts/k8s_render.py` fills in the project id and pipes it to kubectl; it never prints it.

| # | Step | Command | Expected | Check |
|---:|---|---|---|---|
| 0 | pre-flight | step 12; `r make gke-leftover-check` | 1 min *measured* | four checks pass; exit 0 |
| 1 | plan and apply the cluster | `r terraform plan -out=session.plan`, then `r terraform apply session.plan` in `deploy/terraform/cluster` | apply 6 min 26 s and 6 min 34 s *measured* | plan: 4 to add, 0 to change or destroy; apply: 4 added |
| 2 | credentials | `r gcloud container clusters get-credentials milk10k-data --zone us-central1-a` | 1 min | `r kubectl get nodes`: 2 `core` Ready |
| 3 | dry run on the server | `python3 $R deploy/k8s/namespaces.yaml deploy/k8s/lake deploy/k8s/stream \| r kubectl apply --dry-run=server -f -` (after `r kubectl apply -f deploy/k8s/namespaces.yaml`) | 1 min | no error |
| 4 | Secrets and ConfigMaps | `python3 deploy/scripts/k8s_secrets.py` | 1 min | 14 Secrets, 7 ConfigMaps (names only); 6 from session 3 on, without `spark-helpers` |
| 5 | lake services | `python3 $R deploy/k8s/lake \| r kubectl apply -f -`; `r kubectl rollout status` for `statefulset/minio`, `deployment/catalog-db`, `deployment/valkey` in `lake` | 1 min *measured* | all Ready; `r kubectl get pv dp-catalog`: Bound |
| 6 | MinIO buckets and user | `r kubectl apply -f deploy/k8s/lake/minio-init.yaml`; `r kubectl wait --for=condition=complete job/minio-init -n lake` | 1 min *measured* | log ends `buckets raw lakehouse ready` |
| 7 | clinic-db | `r kubectl apply -k deploy/k8s/stream`; `r kubectl rollout status statefulset/clinic-db -n stream` | 1 min *measured* | Ready |
| 8 | Spark Operator | `r helm install spark-operator spark-operator --repo https://kubeflow.github.io/spark-operator --version 2.6.1 -n spark-operator --create-namespace -f deploy/helm/spark-operator.yaml --wait` | 1 min *measured* | controller and webhook Running |
| 9 | batch objects | `python3 $R deploy/k8s/batch \| r kubectl apply -f -` | 1 min | Services `minio`, `catalog-db`, `valkey`, `clinic-db` (ExternalName); RoleBindings `lake-jobs-spark-driver`, `airflow-task-pods` |
| 10 | landing bucket in the cluster | `python3 $R deploy/k8s/batch/fuse-check.yaml \| r kubectl apply -f -` | 1 min | log ends `fuse-check: OK (read-only)` |
| 11 | clinic seed | `python3 $R deploy/k8s/batch/clinic-seed.yaml \| r kubectl apply -f -`; `r kubectl wait --for=condition=complete job/clinic-seed -n batch --timeout=10m` | 1 min *measured* | log: row counts of the seed |
| 12 | sample into MinIO and bronze | `python3 $R deploy/k8s/batch/sample-load.yaml \| r kubectl apply -f -`; wait with `--timeout=30m` | 4 min 11 s *measured* (10,015 images read through FUSE) | log: images uploaded, bronze rows; `mc du` on `raw` about 2.77 GB |
| 13 | **silver-sample** | `python3 $R deploy/k8s/batch/silver-sample.yaml \| r kubectl apply -f -`; watch `r kubectl get sparkapplication silver-sample -n batch` | 2 min 40 s *measured*, including the Spot node's scale-up | state COMPLETED; executors on `batch` (Spot) |
| 14 | output tables | `python3 $R deploy/k8s/batch/table-counts.yaml \| r kubectl apply -f -`; wait | 3 min | exit 0; bronze 10,015 rows each; `silver.isic_images` and `silver.image_clinical` 10,013 rows, as locally (batch design) |
| 15 | gold, then the Feast registry and push table | `python3 $R deploy/k8s/batch/gold-sample.yaml \| r kubectl apply -f -`; wait; then the same with `feast-apply.yaml`, wait `--timeout=15m` | gold 4 min 52 s, Feast 1 min 6 s *measured* | gold log: `image_features` 10,013, `lesion_features` 7,470 rows; Feast log: `Deploying infrastructure for` each of the 4 feature views |
| 16 | airflow-db | `r kubectl apply -k deploy/k8s/airflow`; `r kubectl rollout status statefulset/airflow-db -n airflow` | 1 min *measured* | Ready |
| 17 | Airflow | `r helm install airflow airflow --repo https://airflow.apache.org --version 1.22.0 -n airflow -f deploy/helm/airflow-values.yaml --set defaultAirflowRepository="us-central1-docker.pkg.dev/$GKE_PROJECT/milk10k-data/airflow" --set defaultAirflowTag=3.4.1-py3.12-6954a79 --wait --timeout 15m` | 1 min 9 s *measured* (2 min in session 1) | migration job Completed, every pod Ready |
| 18 | pool and DAG | `r kubectl exec -n airflow deploy/airflow-scheduler -c scheduler -- airflow pools set spark 1 "one Spark job at a time"`; then `airflow dags unpause lake_batch`, which starts the run of the last daily interval, as locally; pause it again only after the run, because a paused DAG's run starts no further task | 1 min | `airflow dags list-import-errors`: none |
| 19 | **DAG run** | watch `airflow dags list-runs lake_batch` and `r kubectl get pods -n batch -w` | 11 min 6 s *measured* (8 task pods; locally 2 min 41 s with warm containers) | run `success`; `prepare_faults` and `drop_faults` skipped; `feast_materialize` success |
| 20 | evidence | `r kubectl get pods,pvc,svc -n lake`, `mc ls`/`mc du` on `raw` and `lakehouse` (step 6's job image), the logs of steps 13-15 and 19, through the redaction filter into `DP_REPORTS_DIR/gke/session-2/`; UI screenshots through `r kubectl port-forward` (Airflow 8080, login `admin` with `AIRFLOW_ADMIN_PASSWORD`) | 15 min | files written, scanned for ids |
| 21 | catalog dump | `python3 $R deploy/k8s/batch/catalog-dump.yaml \| r kubectl apply -f -`; wait | 21 s *measured* | three files under `backups/catalog/` in the lake bucket |
| 22 | volumes off | `r helm uninstall airflow -n airflow`; `r helm uninstall spark-operator -n spark-operator`; delete the StatefulSets and Deployments in `lake`, `stream` and `airflow`, then `r kubectl delete pvc --all -n <namespace>` for each of the three | 1 min *measured* | `r kubectl get pv`: only `dp-catalog` (Released, Retain); `r gcloud compute disks list`: no `pvc-` disk |
| 23 | destroy | `r terraform destroy` in `deploy/terraform/cluster` only (never `base`) | 9 min 28 s to 9 min 38 s *measured* | 4 destroyed |
| 24 | leftover check | `r make gke-leftover-check`; remove the kubeconfig | 1 min *measured* | exit 0; `dp-catalog` kept, not attached |

Expected total: about 2 h 30 min of cluster time, inside the 4 h box. Measured: 2 h 6 min, of which about 36 min was waiting for screenshots and about 36 min went to the four failures below. If step 12 or 19 runs past its window, keep the order and move what is left to the next session; never skip the teardown (steps 21-24).

**If something fails:** wait for `condition=failed` as well as `condition=complete` (`r kubectl wait` on `complete` alone sits out its whole timeout when a job fails). A failed job is re-applied after `r kubectl delete job <name> -n batch` (every job is idempotent: uploads skip existing objects, bronze and silver merge, the seed writes nothing when unchanged). A failed SparkApplication is deleted and applied again. The DAG run is triggered again; tasks retry twice on their own, except the data-quality gate, which does not retry on GKE.

### What session 2 changed

Steps 13 and 17 failed once, step 15 twice with different errors; each passed after a fix, and no step failed twice with the same error.

| Step | Error | Fix |
|---:|---|---|
| 13 | `REQUIRES_SINGLE_PART_NAMESPACE`: in cluster mode the driver reads the properties the operator's `spark-submit` hands it, not the image's `spark-defaults.conf`, so the `lake` catalog was missing | `silver-sample.yaml` repeats the lake settings in `sparkConf`; a test keeps them equal to `spark/conf/spark-defaults.conf` |
| 15 | `ModuleNotFoundError: lake_session`: `push_table.py` imports the Spark jobs' session helper, which the Feast image does not contain | the file is mounted from ConfigMap `spark-helpers` at `/opt/dataplatform/jobs`; since session 3 the Feast image carries it (`38f5fcb`), with a test that imports every job inside the image, and the ConfigMap is gone |
| 15 | `TABLE_OR_VIEW_NOT_FOUND lake.gold.image_features`: `feast apply` reads every data source, and gold did not exist yet | new job `gold-sample.yaml` (`image_stats`, then `gold`) runs first |
| 17 | API server restarted until the install timed out: `PermissionError` on `passwords.json`, which the simple auth manager opens in append mode, and a Secret mount is always read-only | an init container copies the Secret into a writable `emptyDir`; the failed release was upgraded in place (`helm upgrade`, same flags) |

## 14. Session 3: the full set on GCS

Goal: the snapshot unpacked into the lake bucket with every member checked, `full-bronze` and `full-silver` COMPLETED in the `lakegcs` warehouse, and the lake size above 100 GB with `r gcloud storage du`. Time box: 4 h from the cluster apply. Image statistics and gold over the full set are not built yet and are not part of this session. Times marked *measured* come from session 2; the others are estimates.

### Before the session (no cluster)

1. **Images.** The Spark image carries the unpack job, `bronze_full.py`, `catalog_session.py` and the `--full` silver; the Feast image carries `lake_session.py` again. Both were built with Cloud Build at one commit (step 9): `spark:4.1.4-iceberg1.12.0-py3.12-38f5fcb` in 1 min 29 s, `feast:0.69.0-py3.12-38f5fcb` in 2 min 16 s. The manifests pin those tags (`deploy/scripts/k8s_secrets.py` `IMAGES`, the `deploy/k8s/batch/*.yaml` images). ConfigMap `spark-helpers` is gone, so step 4 makes 6 ConfigMaps.
2. **Offline checks pass:** `r make -C dataplatform test`, `r make -C dataplatform test-image`, `r make -C dataplatform gke-helm-check`.
3. **What was tested locally** (same code, local paths):
   - The unpack on the 2.77 GB sample zip (10,017 members): stopped by SIGKILL after 4 batches, restarted, finished; the check matched the central directory, and all 10,015 sha256 values equal `manifest.csv`.
   - A copy with one byte changed in one stored member: that member failed its CRC-32, its batch got no marker, and the run and `--check` both exited 1.
   - `bronze_full.py` over the unpack's member lists and `ISIC_metadata.parquet` limited to the unpacked images: 10,015 rows in each table, and 0 inserted on the second run. `silver.py --full` on that bronze gave the same counts as the sample silver.
4. **The snapshot is still in the landing bucket:**

   ```bash
   r gcloud storage ls -l "gs://$GKE_PROJECT-dp-landing/isic-archive.s3.amazonaws.com/snapshots/"
   # ISIC_images.zip 114077787431, ISIC_metadata.parquet 8085391
   ```

### Steps

The session shell is the one of step 13; `R=deploy/scripts/k8s_render.py`.

| # | Step | Command | Expected | Check |
|---:|---|---|---|---|
| 0 | pre-flight | step 12; `r make gke-leftover-check` | 1 min *measured* | exit 0 |
| 1-11 | cluster and services | steps 1-11 of session 2, in that order (cluster, credentials, dry run, Secrets and ConfigMaps, lake services, MinIO init, clinic-db, Spark Operator, batch objects, FUSE check, clinic seed). Leave out steps 12-19 | 12 min *measured* (apply start to the seed) | as in step 13 |
| 12 | **unpack** | `python3 $R deploy/k8s/batch/full-unpack.yaml \| r kubectl apply -f -`; then `r kubectl wait --for=condition=complete job/full-unpack -n batch --timeout=75m` and, in a second shell, the same with `condition=failed` | Spot node about 2 min, then 30-45 min for 114 GB and 581,007 objects (no full-size run yet); allowed: 60 min | exit 0; the last log line is the summary: `check` `passed`, 581,007 members, 581,002 image objects of 113,871,989,515 bytes; 291 markers under `unpack-state/isic_archive/members/` |
| 13 | **bronze** | `python3 $R deploy/k8s/batch/full-bronze.yaml \| r kubectl apply -f -`; watch `r kubectl get sparkapplication full-bronze -n batch` | 10 min | COMPLETED; driver log: every count under `checks` that names a problem is 0; `isic_image_objects` and `isic_metadata` 581,002 rows each |
| 14 | **silver** | the same with `full-silver.yaml` | 15 min | COMPLETED; driver log: `silver_images`, `dup_sha256_rows_dropped` and `unmapped_diagnosis_rows` (counted, not a failure); `clinic_observations` 9,812, the seed's observations (clinic-db holds only the sample's lesions; 9,877 locally, where the stream writer has added rows) |
| 15 | **lake size** | `r make -C dataplatform gke-lake-size` (on the laptop; no cluster needed) | 5 min | exit 0: `raw/` plus `warehouse/` of the lake bucket at least 100 GB, in bytes, GB (10^9) and GiB (2^30); `unpack-state/`, `backups/` and `reports/` listed, not counted. Write the three numbers in the cost log |
| 16 | evidence | `r kubectl get pods -n batch -o wide` (the executors on the Spot node), the logs of steps 12-15 through the redaction filter into `DP_REPORTS_DIR/gke/session-3/` | 10 min | files written, scanned for ids |
| 17 | catalog dump | as step 21 of session 2 | 21 s *measured* | three files under `backups/catalog/`; the dump now holds the `lakegcs` tables too |
| 18 | volumes off | as step 22 of session 2 (no Airflow release this time) | 1 min *measured* | no `pvc-` disk |
| 19 | destroy | as step 23 of session 2 | 9 min 38 s *measured* | 4 destroyed |
| 20 | leftover check | `r make gke-leftover-check`; remove the kubeconfig | 1 min *measured* | exit 0 |
| 21 | **delete the zip** (asks first; no cluster) | only when step 12's check passed and step 15's sizes are in the cost log; ask "delete ISIC_images.zip from the landing bucket now?" and run it only after an explicit yes: `r gcloud storage rm "gs://$GKE_PROJECT-dp-landing/isic-archive.s3.amazonaws.com/snapshots/ISIC_images.zip"` | 1 min | `r gcloud storage ls -l` on the prefix lists only `ISIC_metadata.parquet`; cost-log row: the deletion, the check it rests on, the bytes freed (114,077,787,431) |

**Cluster-hours.** Steps 1-11 about 0.25 h, step 12 0.6-0.8 h with the Spot scale-up, steps 13-14 about 0.45 h, steps 15-16 about 0.25 h, steps 17-19 about 0.2 h: about 1.8-2.0 h, and 2.3 h if the unpack takes its whole 60 min. That fits the 4 h box with room for one failed step, so the unpack stays in this session. The Spot node runs from step 12 to the end of step 14 plus the autoscaler's idle time: about 1.3-1.6 h.

**Stop and resume.** The session can stop after any step from 12 on; everything it needs persists in the buckets and on `dp-catalog`.

- **Unpack too slow.** If step 12 is not complete 2 h after the apply, run `r kubectl delete job full-unpack -n batch`. The pod gets SIGTERM, finishes the members in flight and leaves the unfinished batch unmarked. Then go to step 17. The next session runs steps 0-11, then step 12 again with the same manifest: batches with a marker are skipped, and progress is the count of markers out of 291 (`r gcloud storage ls "gs://$GKE_PROJECT-dp-lake/unpack-state/isic_archive/members/" | wc -l`).
- **Stalls.** The unpack job (`--stall-seconds 180`) and the full-set Spark drivers (`DP_WATCHDOG_SECONDS=180`, `spark/jobs/watchdog.py`) exit with code 4 after 3 min without progress: no member, listed name or size done, or no Spark task finished while a job is active. The Job then starts a new pod, which resumes from the markers; a SparkApplication that ends this way is deleted and applied again. If a pod still has not ended a minute after its watchdog line, delete it (`r kubectl delete pod -n batch -l job-name=full-unpack`): deleting the pod takes the FUSE sidecar down with it, which frees threads that wait in the kernel. A stall happened once in session 3.
- **Spot preemption.** The Job ignores a pod lost to a disruption (`podFailurePolicy`), and the next pod resumes from the markers. Spark retries a lost executor's tasks.
- **A member fails its CRC-32** (exit 1, `unpack-state/isic_archive/failed/`). The Job fails at once, without retries. Run step 12 once more: a failure that repeats on the same member means the copy in the landing bucket is damaged. Then stop the session after step 17; the zip is not deleted, and the next session first copies it again (step 10, the same STS job at no transfer charge).
- **Bronze or silver fails.** Delete the SparkApplication and apply it again. Both jobs merge, so a re-run writes only what is missing. If the session has to stop, the next one resumes at step 13.

**Cost.**

- *Cluster:* about 2-2.3 cluster-hours at $0.40 plus about 1.5 Spot hours at $0.06: about $0.9-1.0.
- *Object writes, once:* 581,007 objects at $0.005 per 1,000 Class A operations: about $2.9. That assumes one write per object; if Cloud Storage FUSE writes a new file in two operations (an empty object at create, then the content), it is about $5.8 [verify: read the Class A count in Billing after the session].
- *Reads:* the ranged reads of the zip and the FUSE listings (Class B, $0.0004 per 1,000): about $0.5 at most.
- *Storage per month after step 21:* about $3.2.
  - Lake bucket: about 114.1 GB (the images, the other members, the tables) × $0.020 = about $2.3. Billing's GB may be 2^30 bytes; then it is 106.3 × $0.020 = about $2.1 [verify].
  - The sample in the landing bucket: about $0.06.
  - `dp-catalog`: $0.40.
  - Artifact Registry: about $0.45 [verify].
- *Until step 21:* the zip adds about $2.3 a month. The buckets have no soft delete (`retention_duration_seconds = 0` in the base root), so the charge stops when the object is deleted.

### What session 3 measured

Session 3 ran steps 0-12 and 17-20, then step 15 on the laptop. All 581,007 members were written and each passed its size and CRC-32 check, and all 291 markers were written. The final check of step 12 was still running at the stop rule (2 h after the apply), so the Job was stopped. `summary.json` was not written, and bronze and silver (steps 13-14) did not run. Step 15 ran afterwards on the laptop. Session 3b resumed at step 12 (below).

| Step | Expected | Measured | Result |
|---:|---|---|---|
| 0 | 1 min | 37 s | leftover check exit 0; snapshot objects present (114,077,787,431 and 8,085,391 bytes) |
| 1 | 6-7 min | 7 min 8 s | plan 4 to add; apply 4 added |
| 2-11 | 6 min | 5 min 19 s (apply start to the end of the seed: 12 min 27 s) | 14 Secrets, 6 ConfigMaps; seed 4,986 patients, 9,812 observations; FUSE check OK |
| 12 | 30-45 min (60 allowed) | 100 min 28 s to the last batch (17:35:31 to 19:15:59 UTC), then 26 min of the final check before the stop | 291 of 291 markers, no failed member, 0 failure lists; check not finished |
| 15 | 5 min | 10 min 2 s, from the laptop after the teardown | `raw/` 113,999,998,423 bytes = 114.00 GB = 106.17 GiB; `warehouse/` empty; exit 0 (a first run exited 2 on the empty `warehouse/`, fixed in 050aa57) |
| 17 | 21 s | 28 s | three dump files under `backups/catalog/` |
| 18 | 1 min | 50 s | only `dp-catalog` (Released); no `pvc-` disk |
| 19 | 9 min 38 s | 11 min, from the first destroy to the end of Google's delete operation (two interrupted runs, see below) | cluster and node pools gone; state empty |
| 20 | 1 min | 1 min | exit 0; kubeconfig removed |

**Unpack throughput.** The first pod read the zip through one shared file handle: 2.3 MB/s and 427 objects a minute. With one handle per thread and one ranged read per small member, it was 1.37 GB a minute and 7,018 objects a minute (579,007 members and 113.4 GB in 82.5 min of batch time; 64 threads). The large-image batches ran at 70-95 MB/s; the small TBP tiles were limited by the object count (2,000 in about 15 s). Over the whole step, including the rebuild and one stall, it was 1.13 GB a minute.

**What session 3 changed**

| Step | Problem | Fix |
|---:|---|---|
| 12 | 427 objects a minute: Cloud Storage FUSE serves the reads of one file handle one at a time, and the job shared one handle on the zip across 32 threads. Measured in the pod: 3.6 reads/s from 16 threads on one handle, 73 reads/s with a handle per thread | one handle per worker thread, and the local header and data of a small member in one ranged read; Spark image rebuilt (`spark:4.1.4-iceberg1.12.0-py3.12-c1deaa1`, 1 min 57 s) and the Job restarted with 64 threads; the markers made the restart cost about a minute |
| 12 | after 28 batches, every thread waited on FUSE for 6 min and the sidecar logged no error | the pod was deleted and the new pod resumed at batch 29; the stall rule above |
| 12 | the final check took one `stat` per object through FUSE, one request each: over 25 min for 581,002 objects | the check reads the sizes with a pool of threads and also compares the listed names with the index (in the code since a4c62c0; the Spark image is rebuilt before session 3b) |
| 19 | `terraform destroy` was cut off twice by a restart of the tool that ran it; Google's delete operation went on | waited for the operation to finish, then ran `terraform destroy` again: 0 left to destroy, state empty, leftover check clean |

**Requests.** Cloud Monitoring counted 581,320 `WriteObject` and 646,689 `ListObjects` calls on the lake bucket during the session. Both are Class A operations. The lists come from the `implicit-dirs` mount option, which makes Cloud Storage FUSE list a prefix on each lookup of a new name, so Class A came to about 1.23 million operations (about $6.1), not the 581,007 of the estimate. A later write-heavy run should mount the lake bucket without `implicit-dirs`; the folders already exist as objects.

### What session 3b measured

Session 3b ran steps 0-15 and 17-20 within the 2 h box. The unpack job found all 291 markers and ran only its check.

| Step | Expected | Measured | Result |
|---:|---|---|---|
| 0 | 1 min | 36 s | leftover check exit 0; zip and Parquet present |
| 1 | 6-7 min | 6 min 27 s | plan 4 to add; apply 4 added |
| 2-11 | 6 min | 6 min (apply start to the end of the seed: 12 min 26 s) | 14 Secrets, 6 ConfigMaps; seed 9,812 observations; FUSE check OK |
| 12 | a few minutes (check only) | 32 min with sizes read through FUSE, stopped; then 1 min 46 s with the bucket listing | check passed: 581,007 members, 0 mismatches; 581,002 image objects, none missing; `summary.json` written |
| 13 | 10 min | 8 min 9 s | `full-bronze` COMPLETED: 581,002 + 581,002 rows |
| 14 | 15 min | 13 min 49 s failed, then 10 min 33 s | first run: executor OOM-killed in the last MERGE; retry COMPLETED: 581,002 / 0 / 9,812 / 581,002 rows |
| 15 | 5 min | 10 min 32 s, from the laptop | 114,164,231,330 bytes = 114.16 GB = 106.32 GiB; exit 0 |
| 17 | 21 s | 28 s | three dump files under `backups/catalog/` |
| 18 | 1 min | 1 min 1 s | only `dp-catalog` (Released); no `pvc-` disk |
| 19 | 9 min 38 s | 9 min 30 s, run detached | 4 destroyed |
| 20 | 1 min | 34 s | exit 0; kubeconfig removed |

**What session 3b changed**

| Step | Problem | Fix |
|---:|---|---|
| 12 | with 64 threads, the sizes still came through FUSE one request each, about 100 a second: 97 min for 581,002 objects | the check lists names and sizes with the Cloud Storage JSON API (`--gcs-out`, 1,000 objects per request, token from the GKE metadata server); built in the session (`spark:4.1.4-iceberg1.12.0-py3.12-91e6a1d`, 1 min 25 s) |
| 14 | an executor of 3 GiB + 768 MiB was OOM-killed in the MERGE of `silver.image_clinical`; its local checkpoint blocks were lost with it | executors of 2.5 GiB + 1.5 GiB overhead (the overhead holds the Python workers of the row check), 48 shuffle partitions; the retry left the four finished tables unchanged |

**Requests.** With the lake bucket mounted without `implicit-dirs` and the check reading the bucket listing, Class A came to about 1,900 operations (39 writes, 1,819 lists and 1 move on the lake bucket, 37 on the landing bucket). Most of the 180,365 metadata reads (Class B) came from the first check, before it was stopped.

## 15a. Session 4a: Kafka and both Flink jobs on GKE, with a replay source

Goal: both Flink jobs RUNNING as FlinkDeployments of the Flink Kubernetes Operator 1.16.1, reading the in-cluster Kafka, with checkpoints in MinIO; window records of `stream.lesion-activity` and `stream.patient-visits` read back with their window bounds; the topics and the consumer lag. The source is the fixed event list of the local replay test, written into the two CDC topics (`deploy/k8s/stream/stream-replay.yaml`), as tested on minikube. Not in this session: the catalog, the sample lake, Feast, clinic-db, Debezium and the writer (step 15b). Time box: 1.5 h from the cluster apply; teardown starts at 1 h 15 min at the latest, with or without the screenshots.

### Before the session (no cluster)

The images, offline checks and minikube test of step 15b's "Before the session" items 1-3 apply. The replay source is `flink/tests/replay_events.json` (12 lesion observations, 9 visits, out of order, with late events), produced by `replay_produce.py` from the ConfigMap `stream-replay`.

### Steps

The session shell is the one of step 13, with `r` from step 12; `R=deploy/scripts/k8s_render.py`. Every job is waited for on both `condition=complete` and `condition=failed`.

| # | Step | Command | Expected | Check |
|---:|---|---|---|---|
| 0 | pre-flight | step 12; `r make gke-leftover-check` | 1 min *measured* | exit 0 |
| 1 | plan and apply the cluster | as step 1 of session 2 | 6 min 27 s *measured* | plan 4 to add; apply 4 added |
| 2 | credentials | as step 2 of session 2 | 1 min | 2 `core` Ready |
| 3 | namespaces, dry run | `r kubectl apply -f deploy/k8s/namespaces.yaml`; `python3 $R deploy/k8s/lake/minio.yaml deploy/k8s/stream/kafka.yaml deploy/k8s/stream/schema-registry.yaml \| r kubectl apply --dry-run=server -f -` | 1 min | no error |
| 4 | Secrets and ConfigMaps | `r python3 deploy/scripts/k8s_secrets.py` | 30 s | 15 Secrets, 12 ConfigMaps (names only) |
| 5 | MinIO | `python3 $R deploy/k8s/lake/minio.yaml \| r kubectl apply -f -`; `r kubectl rollout status statefulset/minio -n lake`; then `minio-init` as step 6 of session 2 | 2 min | `buckets raw lakehouse ready` |
| 6 | Kafka and Apicurio | `python3 $R deploy/k8s/stream/kafka.yaml deploy/k8s/stream/schema-registry.yaml \| r kubectl apply -f -`; `r kubectl rollout status` for `statefulset/kafka` and `deployment/schema-registry` in `stream` | 3 min | both Ready |
| 7 | topics and registry rule | `python3 $R deploy/k8s/stream/stream-init.yaml \| r kubectl apply -f -`; wait for `kafka-init` and `registry-init` | 1 min | 5 topics; `BACKWARD` |
| 8 | **replay source** | `python3 $R deploy/k8s/stream/stream-replay.yaml \| r kubectl apply -f -`; wait | 2 min | init log: the two CDC topics; log: `replay: 12 events -> cdc.clinic.lesion_observations`, `replay: 9 events -> cdc.clinic.visits` |
| 9 | Flink operator | as step 18 of step 15b | 2 min (1 min on minikube) | operator pod Running; `r kubectl get sa flink -n stream` |
| 10 | **Flink jobs** | `python3 $R deploy/k8s/stream/flink-jobs.yaml \| r kubectl apply -f -`; watch `r kubectl get flinkdeployment -n stream` | 3 min (image pull 0.64 GB) | both `RUNNING` / `STABLE`; `Completed checkpoint` every 10 s in each JobManager log |
| 11 | **window output** | `python3 $R deploy/k8s/stream/stream-check.yaml \| r kubectl apply -f -`; wait | 3 min | records of both topics with `window_start` and `window_end` 5 min apart (5 on `stream.lesion-activity` on minikube) |
| 12 | Kafka topics and lag | `python3 deploy/scripts/show_stream.py lag` (from `dataplatform/`) | 1 min | the topics; groups `flink-lesion-activity` and `flink-patient-visits` with lag 0 |
| 13 | evidence | the logs of steps 5-12 and `r kubectl get flinkdeployment,pods -n stream` through `r` into `DP_REPORTS_DIR/gke/session-4a/`; the screenshots below | 15-45 min | files written, scanned for ids |
| 14 | stop the jobs | `r kubectl delete flinkdeployment --all -n stream` (before the operator goes); `r helm uninstall flink-kubernetes-operator -n flink-operator` | 2 min | no FlinkDeployment left |
| 15 | volumes off | delete the StatefulSets and Deployments in `lake` and `stream`, then `r kubectl delete pvc --all -n lake` and `-n stream` | 1 min | no `pvc-` disk; `dp-catalog` not attached (catalog-db does not run in 4a) |
| 16 | destroy | as step 23 of session 2, run detached with its output in a file | 9 min 30 s *measured* | 4 destroyed |
| 17 | leftover check | `r make gke-leftover-check`; remove the kubeconfig | 1 min *measured* | exit 0 |

**Screenshots** (clean prompt; at most 15 min each), run from the repository root; each command prints through the redaction filter, with no addresses or ids. Saved under `dataplatform/docs/images/` and linked from the cost log only once they exist:

- `gke-flink-running.png`: `clear; python3 dataplatform/deploy/scripts/show_stream.py flink`: both FlinkDeployments `RUNNING` / `STABLE`, their JobManager and TaskManager pods, and the last completed checkpoint of each job.
- `gke-window-output.png`: `clear; python3 dataplatform/deploy/scripts/show_stream.py windows`: the window records of both topics with `window_start` / `window_end`.
- `gke-kafka-lag.png`: `clear; python3 dataplatform/deploy/scripts/show_stream.py lag`: the topics and the lag of both Flink groups.

**Cluster-hours.** Steps 1-8 about 0.3 h, steps 9-12 about 0.15 h, step 13 0.25-0.75 h, steps 14-16 about 0.2 h: about 0.9-1.4 h, inside the 1.5 h box. No Spot node: everything runs on `core`.

**Cost.** About 0.9-1.4 cluster-hours at $0.40: about $0.4-0.6. MinIO's and Kafka's volumes for an hour cost well under $0.01.

### What session 4a measured

Session 4a ran steps 0-17 in 48 min, from the pre-flight to the leftover check. The teardown started 35 min after the apply, well before the 1 h 15 min limit. No step failed.

| Step | Expected | Measured | Result |
|---:|---|---|---|
| 0 | 1 min | 32 s | leftover check exit 0; `admin_cidrs` unchanged |
| 1 | 6 min 27 s | 8 min 0 s | plan 4 to add; apply 4 added |
| 2-4 | 1 min 30 s | 54 s | 2 `core` Ready; dry run without error; 15 Secrets, 12 ConfigMaps |
| 5 | 2 min | 41 s | `buckets raw lakehouse ready` |
| 6 | 3 min | 1 min 3 s | Kafka and Apicurio Ready; Apicurio restarted once (below) |
| 7 | 1 min | 43 s | 5 topics; `BACKWARD` |
| 8 | 2 min | 1 min 15 s | 2 CDC topics of 3 partitions; 12 events to `cdc.clinic.lesion_observations`, 9 to `cdc.clinic.visits` |
| 9 | 2 min | 46 s | chart deployed; operator pod Running; `sa/flink` in `stream` |
| 10 | 3 min | 2 min 47 s to `RUNNING` / `STABLE` | both jobs RUNNING / STABLE, 0 restarts; checkpoints every 10 s in MinIO; the first 23 and 20 (in the evidence logs): 8,624-9,808 and 4,831-6,941 bytes, median 170 and 226 ms, at most 1.6 and 2.1 s |
| 11 | 3 min | 49 s | `stream.lesion-activity` 7 records, `stream.patient-visits` 6, each with `window_start` and `window_end` 5 min apart |
| 12 | 1 min | 17 s | 10 topics; lag 0 on all 6 partitions of both groups (12 of 12 and 9 of 9 read) |
| 13 | 15-45 min | 15 min 19 s | 16 evidence files, 0 ids; three screenshots; 88 and 85 checkpoints completed by then |
| 14 | 2 min | 24 s | no FlinkDeployment left; operator uninstalled |
| 15 | 1 min | 50 s | Kafka's volume took about 20 s to go after its claim; no `pvc-` disk; `dp-catalog` not attached |
| 16 | 9 min 30 s | 9 min 51 s, run detached | 4 destroyed |
| 17 | 1 min | 40 s | exit 0; kubeconfig removed |

**Cluster-hours.** The cluster existed from the apply at 09:55:54 to the end of the destroy at 10:42:09 UTC: 46 min, about 0.77 cluster-hours. The Spot pool stayed at 0 nodes.

**What session 4a changed**

| Step | Observation | Change |
|---:|---|---|
| 6 | Apicurio started with Kafka and exited once (code 1): `kafka:19092` did not resolve, since a headless Service has no DNS record until its pod is ready. It started cleanly on the restart | none needed; in step 15b apply `kafka.yaml` and wait for its rollout before the registry to avoid the restart |
| 13 | the raw `stream-check` lines and the topic descriptions wrapped in a terminal | `show_stream.py` prints the windows (key, bounds, counts) and the topics (partitions, retention) as narrow tables |

## 15b. Session 4b: CDC, Feast and the sample lake

Goal: the Flink jobs of step 15a fed by Debezium from clinic-db instead of the replay, and the first GKE run of the Feast image `38f5fcb` (`feast-apply`, then the freshen consumer pushing windows to Valkey and the push table) on a rebuilt sample lake. Time box: 2.5 h from the cluster apply; stop exactly at the limit. The times below are expectations: those marked *measured* come from sessions 2-4a, the others from local runs and the minikube test.

### Before the session (no cluster)

1. **Images.** No new build. The Flink jobs are unchanged since `flink:2.3.1-py3.12-f1b62b8`. The writer (`clinic/writer.py` with `seed.py`) and the window check (`flink/tools/tail.py`, `avro_wire.py`) come from ConfigMaps, so their images need no change either. The Feast image `feast:0.69.0-py3.12-38f5fcb` and the Spark image `spark:…-91e6a1d` are already in the registry.
2. **Offline checks pass:** `r make -C dataplatform gke-helm-check` (the Airflow and the Flink operator charts render with their values), `r make -C dataplatform test` (with `tests/test_gke_stream.py`: service names and ports equal the jobs' and the connector's defaults, the FlinkDeployments run job files that exist with the image's Flink version and S3 plugin, every ConfigMap and Secret is made by `k8s_secrets.py`, the catalog reset touches only `lake`), and kubeconform over the rendered manifests with the FlinkDeployment schema from the operator chart.
3. **What was tested on a throwaway minikube cluster** (same manifests rendered with a fake project id, the local build of the same Flink image): MinIO with `minio-init`, Kafka, Apicurio, `kafka-init` (5 topics) and `registry-init` (BACKWARD), the operator chart with these values, and `flink-lesion-activity`. The job went RUNNING / STABLE once its source topic existed and completed a checkpoint every 10 s into MinIO (about 8.6 kB, 124-210 ms). After 12 replayed events (`flink/tests/replay_events.json`) in the CDC topic, `stream-check` printed 5 window records with `window_start` and `window_end`, and the consumer group `flink-lesion-activity` showed lag 0 on offset 12. Connect, clinic-db and the writer were left out for memory; they run as in Compose, and the connector config is the same file.
4. **The sample lake is rebuilt.** MinIO's volume was deleted at the end of session 2, but the catalog database on `dp-catalog` still lists the 12 tables of catalog `lake` under `s3://lakehouse`; any job on them would fail on a missing metadata file. Step 12 removes those rows before the sample jobs run again (`deploy/k8s/batch/checks/lake_catalog_reset.sql`, one transaction). The 6 tables of `lakegcs` on Cloud Storage stay. Tested on a restore of session 3b's catalog dump: 12 tables and 8 namespace rows removed, `lakegcs` unchanged, a second run removes nothing.

### Steps

The session shell is the one of step 13, with `r` from step 12; `R=deploy/scripts/k8s_render.py`. Every job is waited for on both `condition=complete` and `condition=failed` (two `r kubectl wait` in parallel, or a loop on the job's status).

| # | Step | Command | Expected | Check |
|---:|---|---|---|---|
| 0 | pre-flight | step 12; `r make gke-leftover-check` | 1 min *measured* | exit 0 |
| 1-11 | cluster and services | steps 1-11 of session 2, in that order, except step 7: `python3 $R deploy/k8s/stream/clinic-db.yaml \| r kubectl apply -f -` (the `stream` kustomization now also holds Kafka, the registry and Connect, which start in step 15); step 4 makes 15 Secrets and 12 ConfigMaps, step 9 adds the ExternalNames `kafka` and `schema-registry` in `batch` | 12 min *measured* (apply start to the seed) | as in steps 1-11 of session 2 |
| 12 | catalog reset | first `python3 $R deploy/k8s/batch/lake-catalog-list.yaml \| r kubectl apply -f -`; wait; read the list. Only if it shows exactly the 12 tables of the sample lake (bronze 2, silver 5, gold 4, stream 1, all `in_minio`, action `remove`) and the 6 `lakegcs` tables as `keep`: `python3 $R deploy/k8s/batch/lake-catalog-reset.yaml \| r kubectl apply -f -`; wait. Otherwise stop and ask | 1 min | reset log: `DELETE 12`, `DELETE 8`; `after`: only `lakegcs 6`; `left in lake 0`. With any other count the guard raises an error and nothing is deleted |
| 13 | sample lake | steps 12, 13 and 15 of session 2 (`sample-load`, `silver-sample`, `gold-sample`) | 12 min *measured* (4 min 11 s, 2 min 40 s, 4 min 52 s) | as there: bronze 10,015, silver 10,013, `image_features` 10,013 and `lesion_features` 7,470 rows |
| 14 | **Feast on GKE** | `python3 $R deploy/k8s/batch/feast-apply.yaml \| r kubectl apply -f -`; wait `--timeout=15m` | 1 min 6 s *measured* in session 2, with the earlier image; this is the first run of `38f5fcb` | log: the push table created, `Deploying infrastructure`; exit 0 |
| 15 | stream services | `python3 $R deploy/k8s/stream/kafka.yaml \| r kubectl apply -f -`; `r kubectl rollout status statefulset/kafka -n stream`; only then the same for `schema-registry.yaml` and `connect.yaml` and their rollouts (step 15a: the registry exits once if it starts before Kafka's name resolves) | 3 min | all Ready, 0 restarts |
| 16 | topics, registry rule, connector | `python3 $R deploy/k8s/stream/stream-init.yaml \| r kubectl apply -f -`; wait for `kafka-init`, `registry-init`; then the same with `connect-register.yaml`, wait for `cdc-register` | 2 min | `kafka-init`: 5 topics; `registry-init`: `BACKWARD`; `cdc-register`: `HTTP 201` (200 on a re-run), connector and task `RUNNING` |
| 17 | writer | `python3 $R deploy/k8s/batch/clinic-writer.yaml \| r kubectl apply -f -`; `r kubectl logs -n batch deploy/clinic-writer --tail=5` | 2 min | visits written at 1 a second; after about 1 min `r kubectl exec -n stream kafka-0 -- /opt/kafka/bin/kafka-topics.sh --bootstrap-server kafka:19092 --list` shows `cdc.clinic.lesion_observations` and `cdc.clinic.visits`. Connect creates them on the first change (`snapshot.mode` `no_data`), so the Flink jobs start only after this check |
| 18 | Flink operator | `r helm install flink-kubernetes-operator flink-kubernetes-operator --repo https://downloads.apache.org/flink/flink-kubernetes-operator-1.16.1/ --version 1.16.1 -n flink-operator --create-namespace -f deploy/helm/flink-operator.yaml --wait` | 2 min (1 min on minikube) | operator pod Running; `r kubectl get sa flink -n stream` |
| 19 | **Flink jobs** | `python3 $R deploy/k8s/stream/flink-jobs.yaml \| r kubectl apply -f -`; watch `r kubectl get flinkdeployment -n stream` | 3 min (image pull 0.64 GB) | both `RUNNING` / `STABLE`; JobManager log: `Completed checkpoint` every 10 s |
| 20 | **change events and window output** | `python3 $R deploy/k8s/stream/cdc-check.yaml \| r kubectl apply -f -`; wait (the last change events of both CDC topics, with `__op` and the source time); once the first windows have closed (5 min windows and a 1 min watermark on the writer's event time: 1-6 min after its first visit), the same with `stream-check.yaml`; `python3 deploy/scripts/show_stream.py cdc` | 8 min with the wait | records of both topics, each with `window_start` and `window_end` 5 min apart; to look again, delete the job and apply it once more |
| 21 | Kafka topics and lag | `python3 deploy/scripts/show_stream.py lag --freshen` (from `dataplatform/`): the topics and the groups `flink-lesion-activity`, `flink-patient-visits` and `feast-freshen` | 2 min | the topics with their partitions; lag 0 or a few records on each group |
| 22 | **freshen push** | `python3 $R deploy/k8s/batch/feast-freshen.yaml \| r kubectl apply -f -`; `r kubectl logs -n batch deploy/feast-freshen --tail=10` | 3 min | `consumer feast-freshen subscribed to stream.lesion-activity`, then a line per pushed batch (records, lesions, push time) |
| 23 | evidence | the logs of steps 12-22, `r kubectl get flinkdeployment,pods -n stream`, `r kubectl get pods -n batch` through `r` into `DP_REPORTS_DIR/gke/session-4b/`; the screenshots below | 20 min (up to 15 min a shot) | files written, scanned for ids |
| 24 | stop the stream | `r kubectl delete -n batch deploy/clinic-writer deploy/feast-freshen`; `r kubectl delete flinkdeployment --all -n stream` (before the operator goes, so its finalizer can finish); `r helm uninstall flink-kubernetes-operator -n flink-operator` | 2 min | no FlinkDeployment left; writer summary in its log |
| 25 | catalog dump | as step 21 of session 2 | 28 s *measured* | three files under `backups/catalog/` |
| 26 | volumes off | as step 22 of session 2 (no Airflow); the `stream` namespace now also holds Kafka's 10 GiB claim | 1 min *measured* | only `dp-catalog` (Released); no `pvc-` disk |
| 27 | destroy | as step 23 of session 2, run detached (`setsid nohup … &`) with its output in a file | 9 min 30 s *measured* | 4 destroyed |
| 28 | leftover check | `r make gke-leftover-check`; remove the kubeconfig | 1 min *measured* | exit 0 |

**Screenshots** (clean prompt; at most 15 min each), run from the repository root through the redaction filter; saved under `dataplatform/docs/images/` and linked from the cost log only once they exist:

- `gke-cdc-events.png`: `clear; python3 dataplatform/deploy/scripts/show_stream.py cdc`: the last change events of `cdc.clinic.lesion_observations` and `cdc.clinic.visits` (operation, ids, event time, source time), then the window records they produced.
- `gke-feast-freshen.png`: `clear; python3 dataplatform/deploy/scripts/show_stream.py feast`: the view lines of `feast-apply`, the freshen consumer's start and last pushes, and the lag of `feast-freshen`.

**Cluster-hours.** Steps 1-11 about 0.2 h, steps 12-14 about 0.25 h (the executors on Spot), steps 15-22 about 0.45 h with the first windows, step 23 0.3-0.75 h with the screenshots, steps 24-27 about 0.25 h: about 1.5-2.0 h. That fits the 2.5 h box with room for one failed step.

**Memory on `core`** (two nodes, about 26 GiB allocatable): the lake services and clinic-db as in session 2, plus Kafka 768 MiB, Apicurio 512 MiB, Connect 1.25 GiB, the operator 768 MiB, two JobManagers of 1 GiB and two TaskManagers of 1.5 GiB, the writer 256 MiB and the freshen consumer 512 MiB: about 9 GiB for the stream. Spark drivers and `feast-apply` (3 GiB each) run before step 15.

**If something fails.**

- **A FlinkDeployment keeps restarting.** Read the JobManager log (`r kubectl logs -n stream deploy/flink-lesion-activity`). `Failed to get metadata for topics [cdc.clinic…]` means the CDC topic does not exist yet: check step 17 and wait; the job recovers by itself once the topic is there.
- **The connector fails** (`cdc-register` exits non-zero, or its status shows `FAILED`). Read `r kubectl logs -n stream deploy/connect`. The publication and the CDC role come from clinic-db's init scripts, which run on its first start with an empty volume.
- **`feast-apply` fails on a missing table.** Step 13 did not finish; run it again (the jobs merge), then step 14.
- Each Job can be re-applied after `r kubectl delete job <name> -n <namespace>`; all of them are idempotent.

**Cost.** About 1.5-2.0 cluster-hours at $0.40 plus about 0.3 Spot hours at $0.06: about $0.6-0.8. The sample jobs read the 10,018 sample objects once through FUSE (Class B, well under $0.01). Kafka's 10 GiB volume for 2 h costs under $0.01.

### What session 4b measured

Session 4b ran steps 0-28 in 1 h 29 min, from the pre-flight to the leftover check. The teardown started 1 h 15 min after the apply, inside the 2 h 15 min limit. Two steps lost time: step 6 was skipped and noticed only after a 5 min wait, and step 15 hit a missing Connect image (below).

| Step | Expected | Measured | Result |
|---:|---|---|---|
| 0 | 1 min | 37 s | leftover check exit 0; `admin_cidrs` unchanged |
| 1 | 6 min 27 s | 6 min 29 s | plan 4 to add; apply 4 added |
| 2-11 | 12 min (apply start to the seed) | 10 min 1 s, 5 min of it lost on step 6 (apply start to the seed: 16 min 51 s) | 15 Secrets, 12 ConfigMaps; `dp-catalog` Bound; FUSE check OK; seed 4,986 patients, 7,470 lesions, 8,128 visits, 9,812 observations |
| 12 | 1 min | 47 s (list 16 s, reset 16 s) | list: the 12 `lake` tables in MinIO and their 8 namespace rows `remove`, the 6 `lakegcs` tables `keep`; reset: `DELETE 12`, `DELETE 8`, `lakegcs` 6 left, 0 in `lake` |
| 13 | 12 min | 14 min 45 s (4 min 9 s, 3 min 34 s, 6 min 35 s) | 10,018 objects uploaded, 0 failed; bronze 10,015 + 10,015; silver 10,013; gold `lesion_features` 7,470, `patient_features` 4,952, `image_labels` 10,013 |
| 14 | 1 min 6 s | 2 min 17 s | first GKE run of `feast:…-38f5fcb`: push table `lake.stream.lesion_activity` ready, `Deploying infrastructure` for the 4 feature views; exit 0 |
| 15 | 3 min | 11 min 40 s | Kafka Ready in 35 s, then Apicurio, both with 0 restarts; Connect `ImagePullBackOff` until its digest was changed, then Ready |
| 16 | 2 min | 1 min 11 s | 5 topics; `BACKWARD`; `cdc-register`: HTTP 201, connector and task `RUNNING` (Debezium 3.7.1.Final) |
| 17 | 2 min | 1 min 15 s | writer at 1 visit a second; `cdc.clinic.lesion_observations` and `cdc.clinic.visits` created by Connect |
| 18 | 2 min | 42 s | operator deployed |
| 19 | 3 min | 3 min 21 s to `RUNNING` / `STABLE` | both jobs RUNNING / STABLE, 0 restarts; by step 23, 44 and 41 checkpoints, median 173 and 204 ms, at most 2.3 s |
| 20 | 8 min | 1 min 58 s | `cdc-check`: 358 and 385 change events (`u` re-examinations, `c` visits, source time within 3 s of the event); `stream-check`: 240 and 252 window records, 15:10-15:15, the first full window after the writer's start |
| 21-22 | 5 min | 3 min 27 s | freshen: 240 windows pushed in 3.60 s (the backlog), then 296 in 0.43 s, 77 s after the window end; lag of `feast-freshen` 0; Flink groups 0-3 (they commit at each checkpoint) |
| 23 | 20 min | 14 min 51 s | 25 evidence files, 0 ids; two screenshots; by then 4 pushes, 1,122 windows, 61-77 s after the window end |
| 24 | 2 min | 48 s | writer, freshen, both FlinkDeployments and both operators gone; writer at 700 visits |
| 25 | 28 s | 28 s | three dump files |
| 26 | 1 min | 38 s | only `dp-catalog` (Released); no `pvc-` disk |
| 27 | 9 min 30 s | 9 min 33 s, run detached | 4 destroyed |
| 28 | 1 min | 31 s | exit 0; kubeconfig removed |

**Cluster-hours.** The cluster existed from the apply at 14:22:19 to the end of the destroy at 15:48:42 UTC: 1 h 26 min, about 1.44 cluster-hours. The Spot node ran the executors of `silver-sample` and `gold-sample`; its lifetime was not recorded (about 0.3 h, by session 2).

**What session 4b changed**

| Step | Problem | Fix |
|---:|---|---|
| 2-11 | step 6 (`minio-init`) was left out; the wait for the job ran its full 5 min on a job that did not exist | ran it; `minio-init.yaml` is not part of `deploy/k8s/lake`, so step 6 stays its own apply |
| 15 | `quay.io/debezium/connect@sha256:254bbc0b…` returned NotFound: the tag `3.7.1.Final` was pushed again the same day (`fc78a4c3…`, built that day, same Debezium and Kafka versions) and quay.io removed the old manifest | `connect.yaml` and `connect-register.yaml` pin the new digest. Trivy (report-only) finds the same 75 findings in both digests: 8 CRITICAL and 40 HIGH, all with a fixed version (netty-handler, kafka-clients) |
| 20 | `stream-check` shows windows, not the change events behind them | `cdc-check.yaml` prints the last change events of both CDC topics, decoded through the registry |

## 15c. Session 5: the multi-source jobs on the full set

Goal: the multi-source jobs of [multi-source.md](multi-source.md) COMPLETED on the 581,002 full-set images in the `lakegcs` warehouse:

- `sources-bronze`, with the per-source counts adding up to the snapshot and equal to the local run;
- `sources-silver`, through the taxonomy gate, and the GX checkpoints of the multi-source tables;
- sha256 and dHash for every image (`sources-image-hashes`, written per chunk);
- `sources-dedup`, with exact duplicates and near-duplicate candidates counted per source pair (nothing dropped);
- a blind sample of 30 near-duplicate candidates as thumbnails, to measure the precision of the dHash level;
- `sources-gold`.

Time box: 4 h from the cluster apply; at 3.5 h stop new work, collect evidence and tear down. A step that runs more than 25 % over its time is stopped and reported. Session 5 stopped at step 14 by that rule (below, *What session 5 changed*), and session 6 at step 14 when an executor ran out of memory (*What session 6 changed*); times marked *measured* come from it, the others are estimates from the local runs, sessions 3b and 4b, and the benchmark under *Plan for the next run*.

### Before the session (no cluster)

Nothing billed per hour runs until these are done.

1. **Collection lists in the landing bucket** (7 objects, metadata only, no images; 93.6 MB), then downloaded back and compared with the sha256 recorded when they were fetched (the download is internet egress, about 0.1 GB: about $0.01):

   ```bash
   r gcloud storage cp "$DP_DATA_DIR"/isic_collections/collection_*.csv "$DP_DATA_DIR/isic_collections/collections.meta.json" \
     "gs://$GKE_PROJECT-dp-landing/isic_collections/"
   mkdir -p "$DP_DATA_DIR/gke/lists-copy"
   r gcloud storage cp "gs://$GKE_PROJECT-dp-landing/isic_collections/*" "$DP_DATA_DIR/gke/lists-copy/"
   python3 tools/check_collection_lists.py "$DP_DATA_DIR/gke/lists-copy" "$DP_DATA_DIR/isic_collections"   # 7 files, sha256 equal
   ```

2. **Spark image with the multi-source jobs.** The manifests `deploy/k8s/batch/sources-*.yaml` pinned `spark:4.1.4-iceberg1.12.0-py3.12-91e6a1d`, which has none of these jobs. Build the committed tree with Cloud Build, Spark only (step 9, about 2.5 min): `r make -C dataplatform cloud-build IMAGES=spark`. Then set the new tag in the seven `sources-*.yaml` manifests and commit (built: `spark:4.1.4-iceberg1.12.0-py3.12-b292b4a`, 1 min 27 s, then `-8e81340`, 1 min 36 s, when the gold job learnt to print the cards, and `-3d12719`, 1 min 31 s, when the statistics met a scan above Pillow's pixel limit; steps 11-12 ran on the first, step 13 on the second, the rest on the third). The same tag goes into `SOURCES_IMAGE` in `deploy/scripts/k8s_secrets.py`, which a test compares with the manifests. `IMAGES` there keeps its tag: it is the Airflow runner's image, and Airflow is not part of this session.
3. **Offline checks pass:** `r make -C dataplatform test`, `r make -C dataplatform test-image`, and kubeconform over the rendered `sources-*.yaml` with the SparkApplication schema from the Spark Operator chart 2.6.1 (`-strict`).
4. **Image with the hashes job.** `3d12719` has no `source_image_hashes.py`: rebuild as in item 2 and set the new tag in the `sources-*.yaml` manifests and `SOURCES_IMAGE` (built: `spark:4.1.4-iceberg1.12.0-py3.12-0c28432`, 1 min 53 s).
5. **The full-set tables are still in the catalog:** step 12 of session 4b lists the 6 `lakegcs` tables as `keep`; `lakegcs.bronze.isic_image_objects` (581,002 rows) is the input of `sources-bronze`.

### Steps

The session shell is the one of step 13; `R=deploy/scripts/k8s_render.py`. Every SparkApplication is applied with `python3 $R deploy/k8s/batch/<name>.yaml | r kubectl apply -f -`, watched with `r kubectl get sparkapplication <name> -n batch -w`, and its driver log goes through the redaction filter (`r kubectl logs <name>-driver -n batch`).

| # | Step | Manifest or command | Expected | Check |
|---:|---|---|---|---|
| 0 | pre-flight | step 12; `r make gke-leftover-check` | 1 min *measured* | exit 0; the lists of step 1 above are in the landing bucket |
| 1-10 | cluster and services | steps 1-10 of session 2 without step 7 (clinic-db): no multi-source job reads clinic-db | apply 6 min 24 s, then 3 min 22 s *measured* | as in step 13 |
| 11 | **sources-bronze** | `sources-bronze.yaml` | 10 min 54 s *measured* | COMPLETED; driver log: `snapshot_rows` and `distinct_isic_ids` 581,002, `problems` empty; per source `list_rows`, `rows`, `rows_minus_published` as in the local run |
| 12 | **sources-silver** | `sources-silver.yaml` | 7 min 0 s *measured* | COMPLETED (exit 0 = the taxonomy gate passed: 0 unmapped images); `source_images` 581,002 rows |
| 13 | **GX** | `sources-gx.yaml` | 2 min 23 s *measured* | COMPLETED (exit 0); log: 4 suites, 24 expectations, 0 failed; `expected_images` 581,002 |
| 14 | **image hashes** | `sources-image-hashes.yaml`: 6 executors of 1 core and 4 GiB, 3 on the Spot node and 3 on `core` (topology spread on `pool`); then `r kubectl get pods -n batch -l spark-role=executor -o wide` | 30-40 min, at most 75 min (*Plan for the next run*); 54 chunks in 1 h 20 min *measured* in session 6, then an executor ran out of memory (*What session 6 changed*) | `HASH_CHUNK` lines, 64 in all; at the end `remaining` 0, `chunks_left` 0, `rows_by_origin` `lake_object` 581,002. Executors: 3 per pool; one that stays `Pending` on `core` means the core budget is smaller than planned (read `r kubectl describe nodes -l pool=core`, *Allocated resources*): the job goes on with the others |
| 15 | **sources-dedup** | `sources-dedup.yaml` (reads `source_image_hashes`) | 10-30 min [verify]: locally 30 s for 21,453 images and 1.08 million comparisons; comparisons grow with the square of the images that share a band | the log's first JSON line `dedup_blocking` gives `band_comparisons`, `largest_bucket`, `close_pairs` and `skipped_buckets` before the write; then COMPLETED with `pairs_by_level_and_sources` and `pairs_same_lesion_or_other`. Not COMPLETED after 30 min: delete it and apply it again with `--max-bucket 500` added to its arguments (the skipped buckets are counted in the report) |
| 16 | **near-duplicate sample** | `sources-dup-sample.yaml`; then `r gcloud storage cp -r "gs://$GKE_PROJECT-dp-lake/reports/session-5/near-dup-sample" "$DP_REPORTS_DIR/gke/session-5/"` and `r gcloud storage rm -r "gs://$GKE_PROJECT-dp-lake/reports/"` | 5 min | log: `drawn` 30; 32 files copied: `pair-01.jpg` to `pair-30.jpg`, `pairs.csv` (to label `same` or `different`), `key.csv` (same lesion id, kept apart so the labels are blind) |
| 17 | **sources-gold** | `sources-gold.yaml` | 10 min | COMPLETED; log: the three tables and one card summary per source |
| 18 | evidence | the driver logs of steps 11-17 through the redaction filter into `DP_REPORTS_DIR/gke/session-5/` | 10 min | files written, scanned for ids |
| 19 | catalog dump | as step 21 of session 2 | 19 s *measured* | three files under `backups/catalog/` |
| 20 | volumes off | as step 22 of session 2 (no Airflow release, no clinic-db) | 1 min *measured* | no `pvc-` disk |
| 21 | destroy | as step 23 of session 2 | 9 min 28 s *measured* | 4 destroyed |
| 22 | leftover check | `r make gke-leftover-check`; remove the kubeconfig | 1 min *measured* | exit 0 |

### What session 5 changed

Steps 0-13 passed, inside their times; step 14 failed twice before its third attempt and was stopped by the 25 % rule; steps 15-17 did not run; the teardown (19-22) ran in full.

| Step | What happened | Fix or result |
|---:|---|---|
| 11-13 | bronze, silver and GX on the full set | bronze equal to the local run for every source (581,002 rows and ids); silver equal except the MILK10k label agreement, which needs the local folder; GX 24 expectations, 0 failed |
| 14 | `File image_stats.py was already registered with a different path`: the manifest listed `image_stats.py` in `pyFiles` and the job ships it again with `addPyFile` | the manifest leaves it out (`faf02e0`); no image read |
| 14 | `DecompressionBombError`: one archive scan has 301,989,888 pixels, above Pillow's default limit of 178,956,970; its task failed 3 times | `image_stats.py` raises the limit to 1,000,000,000 and makes greyscale thumbnails before the RGB conversion, same values (`3d12719`, image rebuilt) |
| 14 | third attempt: 137 of 240 tasks (about 114,000 images) in 42.8 min, CPU-bound on 3 executor cores; the two core nodes used 0.15 and 0.18 cores at one reading (`kubectl top nodes`) | stopped at 44 min (35 min plus 25 %); the job writes at its end, so nothing was kept. A full apply needs about 77 min with this plan |

### Plan for the next run

The next session runs steps 0-10, then 14-22: bronze, silver and GX (11-13) are in the catalog from session 5. Step 14 is now `sources-image-hashes` instead of the image statistics.

**What changed.** The dedup needs only the sha256 and the dHash. `source_image_hashes.py` takes the sha256 from the raw bytes and the dHash from a reduced decode (a JPEG in greyscale at the largest DCT reduction, up to 1/8, that keeps at least 64 pixels on its shorter side; other formats take the statistics' decode). It writes per chunk: 64 fixed chunks of about 9,100 images, one commit each, so a stopped run keeps its finished chunks and the next apply skips them. Its executors may also run on `core`. Their limits equal their requests (1 vCPU, 2560m + 1536m), and `tests/test_k8s_secrets.py` checks that the driver and 3 of them fit on `core` next to the lake services, `airflow-db`, the operator, the Airflow pods, one small Job, GKE's system pods and a margin of 1 vCPU and 4 GiB. The budgets for GKE's system pods (0.8 vCPU, 1.5 GiB on two nodes) and for the chart pods that set no requests are estimates [verify at step 10 with `r kubectl describe nodes -l pool=core`].

**Benchmark** (one core of this machine, Pillow 13.0.0 in the job image, files already in memory: CPU time only). The subset has 2,000 full-set images: a seeded random sample per source (`ham10000` 200, `milk10k` 200, `bcn20000` 250, `pad_ufes_20` 150, `isic2024` 600, `isic_other` 590) plus 10 of the largest files (the 3 largest, scans of 269-280 MiB at 16,640 × 16,384 in TIFF, and 7 of the top 1 % by size).

| Source | Old: sha256 + statistics (ms per image) | New: sha256 + reduced dHash (ms per image) |
|---|---:|---:|
| `ham10000` | 16.2 | 0.5 |
| `milk10k` | 18.0 | 0.6 |
| `bcn20000` | 69.8 | 1.0 |
| `pad_ufes_20` | 53.0 | 1.3 |
| `isic2024` | 1.4 | 0.2 |
| `isic_other` | 83.3 | 11.4 |
| the 10 large files | 566 | 491 |
| full set, weighted by source | 23.5 | 2.9 |

The dHash changes with the decode size. A first version decoded every JPEG at 1/8: on the `isic2024` tiles (most about 130 × 130 pixels) that is about 17 × 17 pixels, and 589 of the 600 hashes differed from the old ones, by up to 21 bits. With the 64-pixel minimum the tiles decode at 1/2 (about 66 × 66), and 319 of the 600 differ, by up to 7 bits; on the other sources at most 6 bits. The table is from that version; the two runs differ by up to 5 % on the old column. The TIFF scans take the normal decode (about 1.55 s each, peak 590 MiB in one process), and 78 objects are over 100 MB: that is why the executors keep 4 GiB. Inside Spark on this machine (4 cores, the local 21,453 images in 4 chunks), the job took 7.3 ms per image and core against 0.4 ms of decode: about 7 ms per image goes to reading, Arrow and the chunk commits.

**Projection for GKE.** Session 5 measured 67.5 ms per image and core with the old method on the 200,000 lowest ids, whose mix costs 30.8 ms on one core here. If the Spark overhead per image is the local one and the rest scales with the core speed, the new job takes 15-18 ms per image and core on GKE: about 25-30 min for 581,002 images on 6 executor cores, plus about 5 min of chunk commits [verify] and the Spot node's start. If instead all of the 36.7 ms difference were a fixed cost per image, it would take 39.5 ms: about 65 min plus the commits. Step 14 is planned at 30-40 min, with 75 min as the limit for the 25 % rule.

The full image statistics (the gold image features and `has_image_stats`) are not in this plan: with the old method on 6 cores they would take about 1.8 h. Gold runs on the statistics that exist, so `has_image_stats` stays false for the full-set images that have none.

**Cluster-hours.** Steps 0-10 about 0.2 h, step 14 0.5-0.65 h (at most 1.25 h), steps 15-17 0.4-0.75 h, steps 18-22 about 0.4 h: about 1.5-2.0 h, at most about 2.6 h. The Spot node runs from step 14 to the end of step 17 plus the autoscaler's idle time: about 1.0-1.6 h, at most about 2.2 h.

Measured in session 5 (stopped at step 14): about 1.69 cluster-hours (apply 10:33 to destroy 12:15 UTC) and about 1.4 Spot hours (from the executor pods, not from Billing).

**Stop and resume.** Every job merges into its table, so a SparkApplication that fails is deleted and applied again; the hashes keep every finished chunk. If the box runs out during step 14, go to step 18: the next session runs steps 0-10, then step 14 again (it computes only the missing chunks), then 15-17. A driver that logs no finished task for 3 min exits with code 4 (`DP_WATCHDOG_SECONDS`, as in session 3).

**Cost.**

- *Cluster:* about 1.5-2.0 cluster-hours at $0.40 plus about 1.0-1.6 Spot hours at $0.06: about $0.7-0.9 (at most about $1.2).
- *Reads:* one object read per image, 581,002 Class B operations at $0.0004 per 1,000: about $0.23. Reads inside the region cost no egress.
- *Writes:* Iceberg data and metadata files (64 commits of the hashes, a few hundred Class A operations in all) and the 32 sample files: under $0.01.
- *Downloads:* the 32 sample files (a few MB): under $0.01.
- *Image build:* about 2.5 build-minutes, inside the free tier.
- *Storage:* the new tables hold hashes and metadata, no images: well under 1 GB [verify after step 18], under $0.02 a month.
- *Total:* about $0.9-1.2 for the session, at most about $1.4.

### What session 6 changed

Session 6 ran the plan above: steps 0-10, then step 14. Step 14 failed on its third attempt after 55 of the 64 chunks were committed; the teardown ran at once, so steps 15-17 did not run.

| Step | What happened | Fix or result |
|---:|---|---|
| 0-10 | pre-flight clean; apply 6 min 32 s; steps 2-10 3 min 25 s | at step 10 the core nodes had 7.84 vCPU and 26.65 GiB allocatable and 1.57 vCPU and 3.11 GiB requested: the driver and 3 executors left 2.27 vCPU and 9.17 GiB free, so 3 executors ran on `core` as planned |
| 14 | first attempt: the driver could not load the executor pod template (`NullPointerException` in `loadPodFromTemplate`): the template held only the topology spread, and Spark reads its container list | the template names the executor container (`spark-kubernetes-executor`), which Spark fills in (`dba810c`); a test checks it |
| 14 | second attempt: 6 executors, 3 on the Spot node and 3 on `core`; chunks of about 9,100 images in 83-107 s, about 0.4-0.7 core per executor | slower than planned. Each object read opens its own HTTPS connection, so the executors waited on the network; stopped after 4 chunks, applied again with 32 reads in flight (`a3a77f1`) |
| 14 | third attempt: 50 more chunks in 76-107 s each (54.8 ms per image and core; 63.3 ms with 8 threads). One Spot-node executor was CPU-throttled in 40 % of its CFS periods. At 21:02 UTC that executor was `OOMKilled` (4 GiB limit): 32 threads keep up to 128 images in memory per batch, and the archive holds scans of 269-280 MiB. The job lost its local checkpoint blocks with the executor (`CHECKPOINT_RDD_BLOCK_ID_NOT_FOUND`) and failed | 55 chunks kept (499,304 images); 9 chunks (81,698 images) left. The log shows 54 chunk lines: chunk 54 was committed, and the row count that runs after the commit (`lake_merge.py`) is what hit the lost blocks, so its line was never printed (found in session 7). Teardown at once |

**Measured against the plan.** The benchmark put the job at 15-18 ms per image and core on GKE, 39.5 ms at worst. It took 54.8 ms: almost all of the time goes to reading (one TLS connection per object, in Python) and Spark, and the decode is a small part. The plan's worst case assumed the session-5 overhead per image; it was higher.

**Before the next run of step 14** (decisions, not made here):

- Memory: bound the bytes in flight per task, not the number of images, or go back to 8 threads.
- Fault tolerance: the job keeps its image list in a local checkpoint, which dies with an executor; computing it again per apply, or checkpointing it to the lake bucket, would let Spark retry a lost executor.
- Speed: reuse connections per read thread (keep-alive). Not measured.
- The chunks left take about 14 min at the session-6 rate, plus the start (counted as 10 at the time; 9 in fact).

**Cluster-hours.** Measured in session 6: about 1.76 cluster-hours (apply 19:27:54 to destroy 21:13:27 UTC) and about 1.4 Spot hours (the batch node from the first executors to the destroy, not from Billing).

### Plan for session 7

Session 7 runs on image `spark:4.1.4-iceberg1.12.0-py3.12-7b7e3a0` (built in 2 min 11 s): steps 0-10, then the missing chunks of step 14 (counted as 10 when planned), a second apply of step 14 that must write nothing, and steps 15-22.

**What changed since session 6.**

- *Memory:* a worker holds at most 1.5 GiB of image bytes at once (`DP_READ_BYTES`), whatever the thread count. A read takes its object's size from a shared budget before it reads the body, and gives it back once the image is hashed; an object larger than the cap is read alone. A test with fake 20 MiB and 100 MiB objects checks the peak at 4 and 32 threads. The 32 threads stay.
- *Recovery:* the job no longer keeps its image list in a local checkpoint. It pins `silver.source_images` and the hashes table to their snapshots at the start and computes the list again from them when Spark needs it, so the work of a lost executor is retried and gives the same rows; finished chunks are still skipped. The merge of each chunk still checkpoints its own input, as Spark 4.1 cannot plan a MERGE whose source still reads the target: an executor lost during a chunk's merge fails the run, and the chunks committed before it stay. Locally, 3 deleted chunks (1,025 images) were computed again with the same sha256 and dHash, and the next run wrote nothing.
- Connection reuse is not part of it.

| # | Step | Expected | Limit |
|---:|---|---|---|
| 0-10 | as in session 6, with the core reading at step 10 | about 11 min | as before |
| 14 | `sources-image-hashes.yaml`: the chunks left (planned as 10 chunks, 90,661 images) | about 14 min at the session-6 rate, plus the start | 40 min |
| 14b | delete the SparkApplication and apply it again | about 5 min: `chunks_written` 0, `computed` 0, `remaining` 0, `table_rows` 581,002 | 10 min |
| 15-17 | dedup, the near-duplicate sample, gold, as in the step table | 25-45 min | 37.5, 6.25 and 12.5 min |
| 18-22 | evidence, catalog dump, volumes off, destroy, leftover check | about 15 min | none |

**Guard.** A supervisor runs steps 14-17 in order, each under its limit, and checks that the Spot node stays while an app runs. Any failure, overrun or lost Spot node means the app is deleted, the finished chunks stay, and the teardown starts at once. A separate watchdog starts the teardown at 2 h 15 min after the apply at the latest, so the destroy ends inside 2.5 h. Both are started before step 14.

**Cluster-hours and cost.** About 1.2-1.9 cluster-hours and 0.8-1.5 Spot hours: about $0.55-0.85, plus 90,661 image reads (about $0.04). If this session fails too, the missing parts are postponed and the data cards say so.

### What session 7 changed

Session 7 ran steps 0-10, step 14, its second apply and step 15. Step 15 stopped after 5 min; the teardown ran at once, so steps 16 and 17 did not run, and no further session is planned.

| Step | What happened | Time (limit) |
|---:|---|---|
| image | Cloud Build of `spark:4.1.4-iceberg1.12.0-py3.12-7b7e3a0` | 2 min 11 s |
| 0-10 | pre-flight and leftover check clean; apply 6 min 2 s; steps 2-10 3 min 4 s; at step 10 the core nodes had 7.84 vCPU and 26.65 GiB allocatable and 1.57 vCPU and 3.11 GiB requested, so the driver and 3 executors left 2.27 vCPU and 9.17 GiB: 3 executors on `core`, 3 on the Spot node | 9 min 6 s (about 11 min) |
| 14 | 9 chunks, 81,698 images, in 822 s of chunk work (83-114 s per chunk, 10.1 ms per image with 6 executors, so about 60 ms per image and core). Executors at about 2.0-2.1 GiB of 4 GiB at mid-run. `table_rows` 581,002, `chunks_left` 0, `remaining` 0 | 16 min 29 s (40 min) |
| 14b | second apply: `chunks_written` 0, `computed` 0, `table_rows` 581,002 | 1 min 55 s (10 min) |
| 15 | dedup: the blocking finished (115,387,740 band comparisons, largest bucket 1,892, 1,691,860 pairs within 3 bits, 27 buckets of more than 2,000 images skipped, 114,387 images in them). Then no Spark task finished for 180 s and the job's no-progress watchdog stopped it (exit 4) | 5 min 5 s (37.5 min) |
| 18-22 | catalog dump 21 s; volumes off; destroy 9 min 58 s; leftover check clean; kubeconfig removed | 11 min 46 s |

**Why step 15 stopped.** Not known. The driver log at the default log level does not name the stage that ran after the blocking: the write of the pairs (the 1.69 million close pairs joined twice to the image table, then the merge). The exact-duplicate join is not the cause: read offline from the table files, the 581,002 files have 581,002 different sha256 values, and the largest group of equal dHash values holds 160 images. The 1.69 million close pairs are themselves a finding: on the full set, 3 bits of a 64-bit dHash do not pick out near duplicates, and the skipped buckets mean the count is not complete.

After the session the candidates were computed offline from the hashes table, with no bucket skipped: 5,287,887 pairs within 3 bits ([multi-source.md](multi-source.md#full-set-computed-offline-from-the-hashes-table)).

**Cluster-hours.** Measured: about 0.75 cluster-hours (apply 07:25:05 to destroy 08:10:16 UTC) and about 0.6 Spot hours (the batch node from the first executors to the destroy, not from Billing).

### Plan for session 8

Session 8 runs steps 0-10, then the dedup, the near-duplicate sample, the image statistics, gold and its export on the full set, then the teardown (18-22). A step that fails or runs over its limit is stopped; what it finished stays.

**Before the session (no cluster).**

1. The two ISIC 2018 Task 3 lists (test, collection 67, 1,512 images; validation, collection 73, 193 images) in the landing bucket, for the `isic2018_split` flag of gold (3 objects, metadata only):

   ```bash
   r gcloud storage cp "$DP_DATA_DIR"/isic_collections_ham_splits/collection_67.csv "$DP_DATA_DIR"/isic_collections_ham_splits/collection_73.csv \
     "$DP_DATA_DIR/isic_collections_ham_splits/collections.meta.json" "gs://$GKE_PROJECT-dp-landing/isic_collections_ham_splits/"
   ```

2. The Spark image with the jobs below: build as in item 2 of *Before the session*, set the new tag in the nine `sources-*.yaml` manifests, then the offline checks of item 3.

**What changed since session 7.**

- *Dedup:* 2 bands of 32 bits and at most 1 bit, chosen from the full-set counts ([multi-source.md](multi-source.md#threshold-for-the-full-set-job)). Locally on the copied tables: 44 s, 6,998,126 band comparisons, largest bucket 992, no bucket skipped, 299,811 pairs, equal to the offline search. Its memory is at least that of the passing full-scale local run (one JVM with a 4 GiB heap and 3 task slots): the driver has 4 GiB plus 1 GiB overhead, and one executor on the Spot node has the 3 slots in a 6 GiB heap plus 2 GiB overhead (session 7: a 3 GiB driver and 3 executors of 2.5 GiB).
- *Watchdog:* the multi-source manifests set `DP_WATCHDOG_SECONDS=600`. Progress is a change in the active jobs, the active stages, the finished tasks, or the bytes the active stages read, write and shuffle. The driver gets a task's byte counts when the task ends (measured locally: a 30 s task showed 0 bytes until it ended), so one task longer than the limit still counts as a stall. 600 s is about 20 times the longest local dedup task (30.5 s). The stop line names the active stages: with a 2 s limit, the local dedup stopped with exit 4 and named stage 73 (`localCheckpoint`).
- *Statistics:* `source_image_stats.py` writes per chunk like the hashes (64 chunks, one commit each; a new apply skips the finished ones) from pinned snapshots, on 6 executors (3 on the Spot node, 3 on `core`) with 32 reads in flight and at most 1.5 GiB of image bytes held per executor. The decode runs one image at a time per executor.
- *Sample:* 30 pairs from two different sources within 1 bit (22,446 candidates), seed 30, written to `reports/session-8/near-dup-sample`.
- *Gold:* the columns for the model and the export ([multi-source.md](multi-source.md#gold-feast-and-the-data-cards)); `sources-gold-export.yaml` writes `gs://$GKE_PROJECT-dp-lake/exports/gold/<version>/`; its driver has 2 GiB of memory overhead, as the files are built in its Python process.

**Statistics benchmark with real reads.** 500 full-set images in a seeded draw (354 `isic2024`, 111 `isic_other`, 12 `ham10000`, 12 `milk10k`, 11 `bcn20000`; 75,656,751 bytes), read from the lake bucket on this machine with the job's reader, one HTTPS request per object:

| Measure | Value |
|---|---:|
| read, one at a time (median), from outside the bucket's region | 1,119 ms |
| read, 32 in flight, per image | 40.6 ms |
| statistics on one core, the draw | 22.2 ms per image |
| statistics per source: `isic2024`, `ham10000`, `milk10k`, `isic_other`, `bcn20000` | 1.3, 18.3, 18.7, 82.1, 97.9 ms |
| statistics, weighted by the full set's sources (`pad_ufes_20` at 53.0 ms from the earlier benchmark) | 24.2 ms per image |
| reduced dHash on one core | 1.9 ms per image |

The download was 75.7 MB of internet egress, about $0.01.

**Projection for GKE.** The reads on GKE stay inside the region, so the read times above do not carry over; the session runs give the time per image and core instead. The hashes job (the same read loop, little compute) took about 60 ms per image and core in session 7. The old statistics job took 67.5 ms in session 5, CPU-bound, on the 200,000 lowest ids, whose mix costs 30.8 ms on one core here against 24.2 ms for the full set. So the statistics should take 60-81 ms per image and core: 60 if the compute hides under the reads, 81 if it adds to the hashes job's time at this machine's core speed [assumption]. At 67.5 ms, 581,002 images on 6 cores take about 1 h 49 min (range 1 h 37 min to 2 h 11 min). Planned at 1 h 50 min; limit 2 h 18 min.

| # | Step | Expected | Limit |
|---:|---|---|---|
| 0-10 | as in session 7, with the core reading at step 10 | about 10 min | 15 min |
| 15 | `sources-dedup.yaml` | about 5 min: `dedup_blocking` with 6,998,126 band comparisons, largest bucket 992, `skipped_buckets` 0, 299,811 close pairs; then COMPLETED | 15 min |
| 16 | `sources-dup-sample.yaml`; copy `reports/session-8/near-dup-sample` as in step 16 of session 5 | 5 min: `drawn` 30, `cross_source` true | 6.25 min |
| 17a | `sources-image-stats.yaml` | 1 h 50 min: 64 `STATS_CHUNK` lines, `remaining` 0, `table_rows` 581,002 | 2 h 18 min |
| 17b | `sources-gold.yaml` | 10 min (locally 67 s): COMPLETED, three tables, one card line per source | 12.5 min |
| 17c | `sources-gold-export.yaml`; copy `manifest.json` into `DP_REPORTS_DIR/gke/session-8/` | 5 min (locally 20 s): `gold_export` with the version and the row counts | 10 min |
| 18-22 | evidence, catalog dump, volumes off, destroy, leftover check | about 15 min | none |

**Guard.** As in session 7: a supervisor runs steps 15-17c in order, each under its limit, and checks that the Spot node stays while an app runs; each driver runs the no-progress watchdog. A failure or an overrun deletes that app and keeps its finished work. If the dedup fails, the sample, gold and the export are skipped and the statistics still run. If the statistics stop, gold and the export run on the chunks that exist, and `has_image_stats` is false for the other images. A lost Spot node starts the teardown. A separate watchdog starts the teardown at 3 h 40 min after the apply at the latest, so the destroy ends inside the 4 h box. Both are started before step 15.

**Cluster-hours and cost.** Expected about 2.7 cluster-hours and 2.4 Spot hours: about $1.07 and $0.14, plus 581,002 image reads (about $0.23), so about $1.45. With every step at its limit, about 3.5 cluster-hours and $1.85; at the 4 h box, about $2.05. The estimates use $0.40 per cluster-hour, $0.06 per Spot hour and $0.0004 per 1,000 reads; Billing is read later.

### What session 8 changed

Session 8 ran steps 0-10, the dedup, the sample, the statistics up to their limit, gold and the export, then the teardown. Every step but the statistics finished inside its limit.

| Step | What happened | Time (limit) |
|---:|---|---|
| before | ISIC 2018 lists uploaded, sha256 equal after a download; Cloud Build of `spark:4.1.4-iceberg1.12.0-py3.12-2d4abc0` | build 2 min 6 s |
| 0-10 | pre-flight and leftover check clean; plan 4 to add; apply 6 min 24 s; steps 2-10 3 min 26 s; the core nodes had the same free room as in session 7 (2.27 vCPU and 9.15 GiB after the statistics driver and 3 executors) | 10 min 38 s (15 min) |
| 15 | dedup: 6,998,126 band comparisons, largest bucket 992, no bucket skipped, 299,811 pairs inserted. Per source pair, the counts and the same-lesion split equal the offline search (15 source pairs, no difference). No sha256 pair | 5 min 15 s (15 min) |
| 16 | 30 cross-source pairs within 1 bit (27 `ham10000`/`isic_other`, 3 `bcn20000`/`isic_other`; 26 at 1 bit, 4 at 0), copied out of the lake bucket with `pairs.csv`; `key.csv` kept in a separate folder; the copy in the bucket removed | 1 min 45 s (6 min 15 s) |
| 17a | statistics: 38 of 64 chunks, 344,723 images, 204-236 s per chunk, then stopped at the limit; the chunks stay. 142.7 ms per image and core, against 67.5 planned; executors at 0.5-0.98 of a core each | 2 h 18 min 26 s (2 h 18 min) |
| 17b | gold on the full set: COMPLETED, three tables, one card line per source | 7 min 55 s (12 min 30 s) |
| 17c | export `gold-935e104fdb37`: 7 Parquet files and the manifest; `source_image_features` and `source_image_labels` 581,002 rows each, `lesion_pair_features` 2,601. Read back with boto3 (the bucket's XML API) and pyarrow: every sha256, size and row count equal to the manifest | 1 min 55 s (10 min) |
| 18-22 | catalog dump 25 s; volumes off; destroy 9 min 30 s; leftover check clean; kubeconfig removed | 11 min 25 s |

**Why the statistics were slower than planned.** Not known. The hashes job, with the same reads and little compute, took about 60 ms per image and core in session 7. If the reads cost the same here, the statistics themselves took about 80 ms per image on a GKE core, about 3.5 times this machine's one-core time; the plan had assumed at most 81 ms in all [verify]. The 26 chunks left (236,279 images) would take about 1 h 32 min at the measured rate, and a new apply skips the 38 that are written. `has_image_stats` is false for those images, and `lesion_pair_features` has a row only where both images of a pair have statistics: 2,601 of the 5,719 MILK10k lesions on the full set, all 5,719 in the local catalog, which has the MILK10k folder.

**Cluster-hours.** Measured: about 2.95 cluster-hours (apply 10:23:07 to destroy 13:20:06 UTC) and about 2.77 Spot hours (the batch node from the dedup's executor to the destroy, not from Billing).

### Plan for session 9

Session 9 runs steps 0-10, the 26 statistics chunks left, a second apply that must write nothing, gold and a new export version, then the teardown (18-22). The export of session 8 stays in the bucket; the new one gets its own version folder.

**What changed since session 8.**

- *Pairs:* `lesion_pair_features` keeps every MILK10k pair with a left join and `has_stats` ([multi-source.md](multi-source.md#gold-feast-and-the-data-cards)); the export manifest adds `rows_by_dataset` and `missing_by_dataset`.
- *Measurement only:* each statistics task adds its timings to a Spark accumulator, and the driver prints one `STATS_TIMING` line per chunk: tasks, images, task wall time, the Python worker's CPU time per wall second, read and compute (sha256, decode, statistics) time per image, and the executor container's CPU per wall second and CFS throttling from its cgroup. The job's settings (executors, threads, memory, chunks) do not change.
- *Found locally with it:* a chunk of 360 images ran 32 tasks over 720 images. The merge helper counts its source after the merge (`source.count()` in `lake_merge.upsert`), and for this job that reads and decodes every image of the chunk a second time. This would account for most of the gap to the planned rate; session 9 confirmed it (*What session 9 changed*). It is not changed in this run.
- The Spark image is rebuilt, as the code changed.

| # | Step | Expected | Limit |
|---:|---|---|---|
| 0-10 | as in session 8, with the core reading at step 10 | about 11 min | 15 min |
| 17a | `sources-image-stats.yaml`: the 26 chunks left (236,279 images) | about 1 h 34 min at the session 8 rate (215.7 s per chunk): 26 `STATS_CHUNK` and `STATS_TIMING` lines, `remaining` 0, `table_rows` 581,002 | 1 h 57 min |
| 17a' | delete the SparkApplication and apply it again | about 3 min: `chunks_written` 0, `computed` 0, `remaining` 0, `table_rows` 581,002 | 10 min |
| 17b | `sources-gold.yaml` | 8 min: COMPLETED; `lesion_pair_features` 5,719 rows | 12 min 30 s |
| 17c | `sources-gold-export.yaml`: a new version | 2 min: `written` true, a version other than `gold-935e104fdb37` | 10 min |
| 18-22 | evidence, catalog dump, volumes off, destroy, leftover check | about 12 min | none |

After the teardown, the new export is read back from the lake bucket with boto3 and pyarrow, as in session 8.

**Guard.** As in session 8: a supervisor runs steps 17a-17c in order, each under its limit, and checks that the Spot node stays while an app runs; each driver runs the no-progress watchdog (600 s). If the statistics stop, the second apply is skipped and gold and the export run on the chunks that exist. A lost Spot node starts the teardown. A separate watchdog starts the teardown at 3 h 40 min after the apply at the latest. Both are started before step 17a.

**Cluster-hours and cost.** Expected about 2.2 cluster-hours and 2.0 Spot hours: about $0.88 and $0.12, plus about 472,600 image reads (the chunk read twice; about $0.19), so about $1.20. With every step at its limit about 3.0 cluster-hours and $1.55; at the 4 h box about $2.05.

### What session 9 changed

Session 9 ran steps 0-10, the 26 statistics chunks left, the second apply, gold and the export, then the teardown. Every step finished inside its limit.

| # | Result |
|---:|---|
| 0-10 | apply 6 min 4 s, steps 2-10 3 min 11 s |
| 17a | statistics: 26 chunks, 236,279 images in 1 h 39 min 25 s (planned 1 h 34 min, limit 1 h 57 min), 208-267 s per chunk; `remaining` 0, `table_rows` 581,002 |
| 17a' | second apply: `chunks_written` 0, `computed` 0, 1 min 55 s |
| 17b | gold: COMPLETED in 8 min 39 s; 236,279 feature versions and 5,719 pair versions appended, labels unchanged |
| 17c | export `gold-0a99197370d9` in 2 min 18 s: 581,002, 581,002 and 6,292 rows; read back with boto3 and pyarrow, every check passing |
| 18-22 | catalog dump 24 s, destroy 9 min 38 s, leftover check clean |

**Why the statistics were slower than planned.** The `STATS_TIMING` lines confirm the double read: every chunk ran 96 tasks over twice its images (472,558 images for 236,279). Per pass, compute took 58.0 ms per image and task wall time 59.0 ms, close to the 67.5 ms planned, with the Python worker busy 0.98 of the time. The reads (311.5 ms per image in a thread) overlap the decode. CFS throttling took 1,854 s of 27,891 s of task time (24-28 % of the periods). Computing the chunk once before the merge would halve the work; it is done and validated locally only (*Plan for session 10*).

**Pair rows.** Gold appended the 5,719 MILK10k pairs, all with statistics. The 573 `isic_other` pair rows of session 8 are still the latest rows of their entities, as gold only appends, so the export has 6,292 pair rows; the manifest shows the split (`rows_by_dataset`).

### Plan for session 10

Session 10 runs steps 0-10, gold and a new export version, then the teardown (18-22). No statistics, hashes or dedup run. The exports of sessions 8 and 9 stay in the bucket.

**What changed since session 9.**

- *Every pair:* `lesion_pair_features` holds every pair of silver `lesion_image_pairs`, of every dataset, keyed by `lesion_id` and `clinical_isic_id`. A lesion can have several pairs: 11 `isic_other` lesions have 2 to 7 (41 pairs), and a clinical image is in one pair only. Session 9 had MILK10k pairs only, because the left-join change also filtered the pairs to MILK10k.
- *Latest build only:* gold appends, per table, the entity keys of each build to `gold.build_entities`, when the set differs from the table's latest build. The export keeps only the latest build's entities; the history in the gold tables is unchanged. The manifest gives each table's build id and `latest_rows_not_in_build`, and the gold log a `GOLD_BUILD` line with the pair counts of silver and of the build per dataset.
- *Single read, validated locally only:* the statistics and hash jobs compute each chunk once (`upsert(..., source_once=True)`: a local checkpoint of the chunk before the merge). Locally, 2 statistics chunks processed 360 and 334 images in 16 tasks each instead of 720 and 668 in 32, in 7.9 s and 4.4 s instead of 10.9 s and 7.2 s; 3 hash chunks took 5.3, 2.3 and 2.2 s instead of 6.1, 3.1 and 3.0 s. It has not run on GKE: the statistics and hash manifests keep the image `59f19db`, and only the gold and export manifests get the new image.
- Full local set: gold 51 s, export 27 s; 7,259 pair rows (milk10k 5,719, isic_other 1,540), equal to silver per dataset; every check of the read-back passing.

| # | Step | Expected | Limit |
|---:|---|---|---|
| 0-10 | as in session 9 | about 10 min | 15 min |
| 17b | `sources-gold.yaml` | about 9 min: COMPLETED; `GOLD_BUILD` with `gold_pairs_by_dataset` equal to `silver_pairs_by_dataset` | 12 min 30 s |
| 17c | `sources-gold-export.yaml`: a new version | about 2 min 30 s: `written` true, `lesion_pair_features` rows equal to silver, `latest_rows_not_in_build` 573 or more for the pairs | 10 min |
| 18-22 | evidence, catalog dump, volumes off, destroy, leftover check | about 12 min | none |

After the teardown the new export is read back with boto3 and pyarrow, and its pair rows per dataset are compared with the `GOLD_BUILD` line.

**Guard.** As in session 9: a supervisor runs 17b and 17c, each under its limit, each driver has the no-progress watchdog (600 s), a lost Spot node starts the teardown, and a separate watchdog starts the teardown 3 h 40 min after the apply at the latest.

**Cluster-hours and cost.** Expected about 0.6 cluster-hours: about $0.24, Spot about $0.03, so about $0.30. With every step at its limit about 0.85 cluster-hours and $0.40.

### What session 10 changed

Session 10 ran steps 0-10, gold and the export, then the teardown. Every step finished inside its limit.

| # | Result |
|---:|---|
| 0-10 | apply 6 min 1 s, steps 2-10 2 min 56 s |
| 17b | gold: COMPLETED in 8 min 12 s; `GOLD_BUILD`: silver and the build both have 5,719 milk10k and 1,540 isic_other pairs; 1,540 pair versions appended, features and labels unchanged; the first build record of the three tables |
| 17c | export `gold-cc6dd6abf21a` in 2 min 16 s: 581,002, 581,002 and 7,259 rows; read back with boto3 and pyarrow, every check passing; every pair with statistics |
| 18-22 | catalog dump 19 s, destroy 9 min 27 s, leftover check clean |

**No rows left out.** `latest_rows_not_in_build` is 0 for the three tables, not the 573 the plan expected. With the key `(lesion_id, clinical_isic_id)`, the 573 `isic_other` rows of session 8 are pairs that silver still holds, so the new build gave them new versions (with `has_stats`) instead of leaving them out. The export equals silver per dataset. The test with a pair that leaves silver covers the case where an entity drops out.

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
