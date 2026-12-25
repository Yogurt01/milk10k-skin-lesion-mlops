variable "project_id" {
  description = "The new project of the GKE block (terraform.tfvars, gitignored; never committed)."
  type        = string
}

variable "region" {
  description = "Region of the buckets, the registry and Cloud Build."
  type        = string
  default     = "us-central1"
}

variable "zone" {
  description = "Zone of the cluster and of the catalog disk (a zonal disk attaches only in its own zone)."
  type        = string
  default     = "us-central1-a"
}

variable "catalog_disk_gb" {
  description = "Size of the kept catalog disk (PostgreSQL of the Iceberg JDBC catalog and the Feast registry)."
  type        = number
  default     = 10
}

variable "allow_bucket_destroy" {
  description = "Let terraform destroy delete non-empty buckets. Keep false until the end of the block: the landing bucket holds the 114 GB snapshot."
  type        = bool
  default     = false
}
