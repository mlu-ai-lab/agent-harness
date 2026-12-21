terraform {
  required_version = ">= 1.8, < 2"

  required_providers {
    google-beta = {
      source  = "hashicorp/google-beta"
      version = "= 7.46.1"
    }
    google = {
      source  = "hashicorp/google"
      version = "= 7.46.1"
    }
  }
}

provider "google" {
  project = var.project_id
  region  = var.region
}

provider "google-beta" {
  project = var.project_id
  region  = var.region
}
