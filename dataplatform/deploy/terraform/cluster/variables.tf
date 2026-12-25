variable "project_id" {
  description = "The new project of the GKE block (terraform.tfvars, gitignored; never committed)."
  type        = string
}

variable "region" {
  description = "Region of the base root's resources."
  type        = string
  default     = "us-central1"
}

variable "zone" {
  description = "Zone of the cluster: the zone of the catalog disk."
  type        = string
  default     = "us-central1-a"
}

variable "cluster_name" {
  description = "Name of the session cluster."
  type        = string
  default     = "milk10k-data"
}

variable "admin_cidrs" {
  description = "Networks allowed to reach the control plane (your public address as a /32)."
  type        = list(string)
}

variable "node_plan" {
  description = <<-EOT
    Node plan, chosen from the quotas read in the runbook (docs/gke-runbook.md, step 6):
    full    - core 2 x e2-standard-4 + batch 0-1 x e2-standard-4 Spot (needs 12 vCPU)
    reduced - core 2 x e2-standard-4, no batch pool; the full-set jobs run with fewer executors on core (8 vCPU)
    minimal - core 2 x e2-standard-2, no batch pool; one stack per session, the stream stack without Connect (4 vCPU)
  EOT
  type        = string
  default     = "full"

  validation {
    condition     = contains(["full", "reduced", "minimal"], var.node_plan)
    error_message = "node_plan must be full, reduced or minimal."
  }
}

variable "boot_disk_type" {
  description = "Boot disk type of the nodes: pd-balanced counts against the SSD quota, pd-standard does not."
  type        = string
  default     = "pd-balanced"
}

variable "boot_disk_gb" {
  description = "Boot disk size per node."
  type        = number
  default     = 50
}

variable "session_hours" {
  description = "Length of the no-upgrade maintenance exclusion from the time of the apply."
  type        = number
  default     = 8
}
