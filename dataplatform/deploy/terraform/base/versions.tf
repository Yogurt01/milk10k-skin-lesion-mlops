# Kept root of the GKE block (docs/gke-design.md §5.1): everything that stays between sessions. Applied once before
# session 1 and destroyed at the end of the block.
#
# State: the default local backend (terraform.tfstate here, gitignored, never printed); a copy goes under DP_DATA_DIR
# after each apply. The leftover check (deploy/scripts/leftover_check.py) works from the project, not from the state.
terraform {
  required_version = ">= 1.17.0, < 2.0.0"

  required_providers {
    google = {
      source  = "hashicorp/google"
      version = "= 8.12.0"
    }
  }
}

provider "google" {
  project = var.project_id
  region  = var.region

  # Bill API quota to this project, not to the client's default (user credentials from application-default login).
  billing_project       = var.project_id
  user_project_override = true

  # On every resource that takes labels: the leftover check and the billing report find them by these.
  default_labels = local.labels
}
