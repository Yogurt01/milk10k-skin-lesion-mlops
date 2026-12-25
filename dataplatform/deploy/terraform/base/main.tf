# Kept resources of the GKE block: APIs, the image registry, the two buckets, the catalog disk and the service
# accounts (no keys). The data is the ISIC archive (CC BY-NC, non-commercial use, attribution); both buckets are
# private. The USD 100 budget is created by hand in the console (docs/gke-runbook.md), so no destroy can remove it.

locals {
  labels = {
    app     = "milk10k-data"
    purpose = "course-demo"
  }

  apis = toset([
    "artifactregistry.googleapis.com",
    "cloudbuild.googleapis.com",
    "cloudresourcemanager.googleapis.com",
    "compute.googleapis.com",
    "container.googleapis.com",
    "iam.googleapis.com",
    "iamcredentials.googleapis.com",
    "logging.googleapis.com",
    "serviceusage.googleapis.com",
    "storage.googleapis.com",
    "storagetransfer.googleapis.com",
  ])
}

data "google_project" "this" {
  project_id = var.project_id
}

# Kept enabled on destroy: APIs cost nothing, and the project is deleted at the end of the block.
resource "google_project_service" "apis" {
  for_each = local.apis

  service            = each.value
  disable_on_destroy = false
}

# --- Images -------------------------------------------------------------------------------------------------------

# Cloud Build pushes here (cloudbuild/*.yaml); the nodes pull from here (image streaming needs Artifact Registry).
resource "google_artifact_registry_repository" "images" {
  location      = var.region
  repository_id = "milk10k-data"
  format        = "DOCKER"
  description   = "Data platform images for GKE (Spark, Flink, Feast, Airflow)"

  # A tag is the commit sha and never points to another image later; a rebuild needs a new commit.
  docker_config {
    immutable_tags = true
  }

  depends_on = [google_project_service.apis]
}

# --- Buckets ------------------------------------------------------------------------------------------------------

# landing: the Storage Transfer Service target (the snapshot zip, its metadata, the sample package), catalog dumps and
# the Cloud Build source uploads. lake: the full-set warehouse, the unpacked images and the reports.
# Private (uniform access, public access prevention), no versioning, no soft delete (nothing billable stays after a
# delete).
resource "google_storage_bucket" "this" {
  for_each = toset(["landing", "lake"])

  name          = "${var.project_id}-dp-${each.key}"
  location      = var.region
  storage_class = "STANDARD"

  uniform_bucket_level_access = true
  public_access_prevention    = "enforced"
  force_destroy               = var.allow_bucket_destroy

  versioning {
    enabled = false
  }

  soft_delete_policy {
    retention_duration_seconds = 0
  }

  # The Cloud Build source uploads are not needed after the build.
  dynamic "lifecycle_rule" {
    for_each = each.key == "landing" ? [1] : []
    content {
      condition {
        age            = 7
        matches_prefix = ["cloud-build-source/"]
      }
      action {
        type = "Delete"
      }
    }
  }

  depends_on = [google_project_service.apis]
}

# --- Catalog disk -------------------------------------------------------------------------------------------------

# The one disk kept between sessions: the catalog database (Iceberg JDBC catalog, Feast registry). A static
# PersistentVolume in the session points at it; standard disk, not counted against the SSD quota.
resource "google_compute_disk" "catalog" {
  name = "dp-catalog"
  zone = var.zone
  type = "pd-standard"
  size = var.catalog_disk_gb

  depends_on = [google_project_service.apis]
}

# --- Service accounts (no keys) -----------------------------------------------------------------------------------

resource "google_service_account" "this" {
  for_each = {
    nodes       = "Data platform GKE nodes"
    lake-jobs   = "Data platform lake jobs (Workload Identity)"
    cloud-build = "Data platform Cloud Build"
  }

  account_id   = "dp-${each.key}"
  display_name = each.value

  depends_on = [google_project_service.apis]
}

# Nodes: the logging, monitoring and metadata writes every node needs, and image pulls from the one repository.
resource "google_project_iam_member" "nodes_default" {
  project = var.project_id
  role    = "roles/container.defaultNodeServiceAccount"
  member  = google_service_account.this["nodes"].member
}

resource "google_artifact_registry_repository_iam_member" "nodes_pull" {
  location   = google_artifact_registry_repository.images.location
  repository = google_artifact_registry_repository.images.name
  role       = "roles/artifactregistry.reader"
  member     = google_service_account.this["nodes"].member
}

# Lake jobs: write the lake bucket, read the landing bucket. The Workload Identity binding to the Kubernetes
# ServiceAccount is in the cluster root (the identity pool exists only while a cluster does).
resource "google_storage_bucket_iam_member" "lake_jobs" {
  for_each = {
    lake    = "roles/storage.objectAdmin"
    landing = "roles/storage.objectViewer"
  }

  bucket = google_storage_bucket.this[each.key].name
  role   = each.value
  member = google_service_account.this["lake-jobs"].member
}

# Cloud Build: push to the repository, read its source upload from the landing bucket, write its logs.
resource "google_artifact_registry_repository_iam_member" "cloud_build_push" {
  location   = google_artifact_registry_repository.images.location
  repository = google_artifact_registry_repository.images.name
  role       = "roles/artifactregistry.writer"
  member     = google_service_account.this["cloud-build"].member
}

resource "google_storage_bucket_iam_member" "cloud_build_source" {
  bucket = google_storage_bucket.this["landing"].name
  role   = "roles/storage.objectViewer"
  member = google_service_account.this["cloud-build"].member
}

resource "google_project_iam_member" "cloud_build_logs" {
  project = var.project_id
  role    = "roles/logging.logWriter"
  member  = google_service_account.this["cloud-build"].member
}

# Storage Transfer Service: its Google-managed service agent writes the snapshot into the landing bucket only.
data "google_storage_transfer_project_service_account" "this" {
  project    = var.project_id
  depends_on = [google_project_service.apis]
}

# The STS sink roles from the Storage Transfer docs (Cloud Storage sink): legacyBucketWriter (buckets.get, objects
# create/delete/list) and objectViewer (objects.get), on the landing bucket only.
resource "google_storage_bucket_iam_member" "transfer_landing" {
  for_each = toset(["roles/storage.legacyBucketWriter", "roles/storage.objectViewer"])
  bucket   = google_storage_bucket.this["landing"].name
  role     = each.value
  member   = data.google_storage_transfer_project_service_account.this.member
}
