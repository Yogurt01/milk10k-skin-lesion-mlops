# Identity of the Jenkins GKE stage (deploy/README.md). Jenkins runs on the laptop, not in Google Cloud, and never holds
# a long-lived secret: the owner mints a 1-hour access token of this service account by impersonation
# (`make gke-ci-token`, no key file) while the build waits at its approval step. The account may push images to the one
# registry and authenticate to the cluster; what it may do inside the cluster comes from Kubernetes RBAC in namespace
# milk10k only (k8s/ci-rbac-gke.yaml.tmpl, `make gke-ci-rbac`). It has no access to the model bucket: the API Pods read
# the package through their own Workload Identity (main.tf). No google_service_account_key anywhere.

resource "google_service_account" "ci" {
  account_id   = "milk10k-ci"
  display_name = "MILK10k Jenkins deploy (short-lived tokens only)"
  description  = "Pushes the API image and deploys the chart in namespace milk10k; used only through 1-hour impersonated tokens."

  depends_on = [google_project_service.apis]
}

# Push the API image to the one repository (immutable tags: a pushed tag can never be moved).
resource "google_artifact_registry_repository_iam_member" "ci_push" {
  location   = google_artifact_registry_repository.images.location
  repository = google_artifact_registry_repository.images.name
  role       = "roles/artifactregistry.writer"
  member     = "serviceAccount:${google_service_account.ci.email}"
}

# Read the cluster's metadata: the minimum IAM role for a principal whose Kubernetes rights come from RBAC.
resource "google_project_iam_member" "ci_cluster_viewer" {
  project = var.project_id
  role    = "roles/container.clusterViewer"
  member  = "serviceAccount:${google_service_account.ci.email}"
}

# Only the owner may mint this account's tokens, and only on this account (never a project-level binding).
resource "google_service_account_iam_member" "ci_token_creator" {
  service_account_id = google_service_account.ci.name
  role               = "roles/iam.serviceAccountTokenCreator"
  member             = "user:${var.ci_token_creator}"
}
