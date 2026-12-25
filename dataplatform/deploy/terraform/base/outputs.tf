output "registry" {
  description = "Image prefix for the cluster root and the manifests."
  value       = "${google_artifact_registry_repository.images.location}-docker.pkg.dev/${var.project_id}/${google_artifact_registry_repository.images.repository_id}"
}

output "buckets" {
  description = "The landing and lake buckets."
  value       = { for k, b in google_storage_bucket.this : k => b.name }
}

output "catalog_disk" {
  description = "The kept catalog disk (zone/name)."
  value       = "${google_compute_disk.catalog.zone}/${google_compute_disk.catalog.name}"
}

output "service_accounts" {
  description = "E-mail addresses of the service accounts (no keys exist)."
  value       = { for k, sa in google_service_account.this : k => sa.email }
}
