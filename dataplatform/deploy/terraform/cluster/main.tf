# The session cluster: zonal, REGULAR channel, Workload Identity, the Cloud Storage FUSE CSI driver, image streaming,
# the control plane reachable only from admin_cidrs. Two pools: `core` (on demand) and `batch` (Spot, 0-1 node,
# tainted, Spark executors only). No surge node during an upgrade, and a no-upgrade exclusion for the session.

locals {
  labels = {
    app     = "milk10k-data"
    purpose = "course-demo"
  }

  plans = {
    full    = { core_type = "e2-standard-4", core_count = 2, batch = true }
    reduced = { core_type = "e2-standard-4", core_count = 2, batch = false }
    minimal = { core_type = "e2-standard-2", core_count = 2, batch = false }
  }
  plan = local.plans[var.node_plan]

  # Kept resources of the base root, found by name (this root does not read the base root's state).
  nodes_sa     = "dp-nodes@${var.project_id}.iam.gserviceaccount.com"
  lake_jobs_sa = "dp-lake-jobs@${var.project_id}.iam.gserviceaccount.com"

  # Kubernetes ServiceAccounts that act as Google service accounts through Workload Identity.
  workload_identities = {
    lake-jobs = { namespace = "batch", gsa = local.lake_jobs_sa }
  }
}

data "google_service_account" "nodes" {
  account_id = local.nodes_sa
}

data "google_service_account" "lake_jobs" {
  account_id = local.lake_jobs_sa
}

resource "google_container_cluster" "this" {
  name     = var.cluster_name
  location = var.zone

  deletion_protection = false

  # The default pool is created and removed at once; the two pools below are the only ones.
  remove_default_node_pool = true
  initial_node_count       = 1
  node_config {
    service_account = data.google_service_account.nodes.email
    oauth_scopes    = ["https://www.googleapis.com/auth/cloud-platform"]
    disk_size_gb    = 30
    disk_type       = "pd-standard"
  }

  network         = "default"
  networking_mode = "VPC_NATIVE"
  ip_allocation_policy {}

  release_channel {
    channel = "REGULAR"
  }

  workload_identity_config {
    workload_pool = "${var.project_id}.svc.id.goog"
  }

  master_authorized_networks_config {
    dynamic "cidr_blocks" {
      for_each = var.admin_cidrs
      content {
        cidr_block   = cidr_blocks.value
        display_name = "admin-${cidr_blocks.key}"
      }
    }
  }

  addons_config {
    # The landing bucket's sample prefix and the reports prefix are mounted into task pods (gke-design §4.5).
    gcs_fuse_csi_driver_config {
      enabled = true
    }
    http_load_balancing {
      disabled = true
    }
  }

  # Pods start before the whole 2-3 GB image is pulled (Artifact Registry images only).
  node_pool_defaults {
    node_config_defaults {
      gcfs_config {
        enabled = true
      }
    }
  }

  # No minor or node upgrade during the session: a window at night and an exclusion from the apply for session_hours.
  maintenance_policy {
    daily_maintenance_window {
      start_time = "03:00"
    }
    maintenance_exclusion {
      exclusion_name = "session"
      start_time     = plantimestamp()
      end_time       = timeadd(plantimestamp(), "${var.session_hours}h")
      exclusion_options {
        scope = "NO_MINOR_OR_NODE_UPGRADES"
      }
    }
  }

  logging_config {
    enable_components = ["SYSTEM_COMPONENTS"]
  }
  monitoring_config {
    enable_components = ["SYSTEM_COMPONENTS"]
    managed_prometheus {
      enabled = false
    }
  }

  resource_labels = local.labels

  lifecycle {
    # node_config describes the removed default pool only; the exclusion is fixed at creation.
    ignore_changes = [node_config, maintenance_policy]
  }
}

resource "google_container_node_pool" "core" {
  name       = "core"
  cluster    = google_container_cluster.this.id
  location   = var.zone
  node_count = local.plan.core_count

  management {
    auto_repair  = true
    auto_upgrade = true # required on a release channel; the exclusion above holds upgrades during the session
  }

  # No extra node during an upgrade (it would need quota the plan does not have, and cost).
  upgrade_settings {
    strategy        = "SURGE"
    max_surge       = 0
    max_unavailable = 1
  }

  node_config {
    machine_type    = local.plan.core_type
    disk_size_gb    = var.boot_disk_gb
    disk_type       = var.boot_disk_type
    image_type      = "COS_CONTAINERD"
    service_account = data.google_service_account.nodes.email
    oauth_scopes    = ["https://www.googleapis.com/auth/cloud-platform"]
    labels          = { pool = "core" }

    workload_metadata_config {
      mode = "GKE_METADATA"
    }

    shielded_instance_config {
      enable_secure_boot          = true
      enable_integrity_monitoring = true
    }

    resource_labels = local.labels
  }
}

resource "google_container_node_pool" "batch" {
  count = local.plan.batch ? 1 : 0

  name               = "batch"
  cluster            = google_container_cluster.this.id
  location           = var.zone
  initial_node_count = 0

  autoscaling {
    min_node_count = 0
    max_node_count = 1
  }

  management {
    auto_repair  = true
    auto_upgrade = true
  }

  upgrade_settings {
    strategy        = "SURGE"
    max_surge       = 0
    max_unavailable = 1
  }

  node_config {
    machine_type    = "e2-standard-4"
    spot            = true
    disk_size_gb    = var.boot_disk_gb
    disk_type       = var.boot_disk_type
    image_type      = "COS_CONTAINERD"
    service_account = data.google_service_account.nodes.email
    oauth_scopes    = ["https://www.googleapis.com/auth/cloud-platform"]
    labels          = { pool = "batch" }

    # Only pods that tolerate it (the Spark executors of the full-set jobs) run here.
    taint {
      key    = "batch"
      value  = "spot"
      effect = "NO_SCHEDULE"
    }

    workload_metadata_config {
      mode = "GKE_METADATA"
    }

    shielded_instance_config {
      enable_secure_boot          = true
      enable_integrity_monitoring = true
    }

    resource_labels = local.labels
  }

  lifecycle {
    # The autoscaler changes the node count; Terraform does not fight it.
    ignore_changes = [initial_node_count]
  }
}

# Workload Identity: the Kubernetes ServiceAccount acts as the Google service account of the base root.
resource "google_service_account_iam_member" "workload_identity" {
  for_each = local.workload_identities

  service_account_id = "projects/${var.project_id}/serviceAccounts/${each.value.gsa}"
  role               = "roles/iam.workloadIdentityUser"
  member             = "serviceAccount:${var.project_id}.svc.id.goog[${each.value.namespace}/${each.key}]"

  depends_on = [google_container_cluster.this]
}
