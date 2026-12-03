# Read by scripts/gke.sh (make gke-*). None of these is a secret.

output "project_id" {
  value = var.project_id
}

output "zone" {
  value = var.zone
}

output "cluster_name" {
  value = google_container_cluster.this.name
}

output "image_repository" {
  description = "Image name without a tag, for docker push and the Helm value image.repository."
  value       = "${google_artifact_registry_repository.images.location}-docker.pkg.dev/${var.project_id}/${google_artifact_registry_repository.images.repository_id}/milk10k-api"
}

output "model_bucket" {
  description = "Private bucket that holds the model package during the test."
  value       = google_storage_bucket.model.name
}

# For `make gke-ci-static` and `make gke-ci-token` (scripts/gke.sh). The endpoint and the CA are marked sensitive so
# that `terraform apply` does not print them; `terraform output -raw` still reads them.
output "ci_service_account" {
  description = "E-mail of the CI service account (impersonated for 1-hour tokens; no key)."
  value       = google_service_account.ci.email
}

output "ci_endpoint" {
  description = "Public endpoint of the cluster's control plane (reachable only from admin_cidrs)."
  value       = google_container_cluster.this.endpoint
  sensitive   = true
}

output "ci_cluster_ca" {
  description = "Cluster CA certificate, base64, for the CI kubeconfig."
  value       = google_container_cluster.this.master_auth[0].cluster_ca_certificate
  sensitive   = true
}
