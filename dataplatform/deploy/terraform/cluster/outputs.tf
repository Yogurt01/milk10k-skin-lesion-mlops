output "cluster" {
  description = "Cluster name and zone (gcloud container clusters get-credentials <name> --zone <zone>)."
  value       = { name = google_container_cluster.this.name, zone = google_container_cluster.this.location }
}

output "node_plan" {
  description = "The node plan of this session."
  value       = merge(local.plan, { name = var.node_plan })
}
