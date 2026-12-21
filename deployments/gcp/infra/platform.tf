data "google_project" "current" {
  project_id = var.project_id
}

resource "google_project_service" "apis" {
  for_each = toset([
    "aiplatform.googleapis.com",
    "artifactregistry.googleapis.com",
    "compute.googleapis.com",
    "dns.googleapis.com",
    "iap.googleapis.com",
    "logging.googleapis.com",
    "run.googleapis.com",
    "secretmanager.googleapis.com",
    "servicenetworking.googleapis.com",
    "sqladmin.googleapis.com",
  ])

  service            = each.value
  disable_on_destroy = false
}

resource "google_compute_network" "private" {
  name                    = var.prefix
  auto_create_subnetworks = false
  depends_on              = [google_project_service.apis]
}

resource "google_compute_subnetwork" "private" {
  name                     = var.prefix
  ip_cidr_range            = var.subnet_cidr
  network                  = google_compute_network.private.id
  private_ip_google_access = true
}

resource "google_compute_global_address" "sql" {
  name          = "${var.prefix}-sql"
  purpose       = "VPC_PEERING"
  address_type  = "INTERNAL"
  prefix_length = 16
  network       = google_compute_network.private.id
}

resource "google_service_networking_connection" "sql" {
  network                 = google_compute_network.private.id
  service                 = "servicenetworking.googleapis.com"
  reserved_peering_ranges = [google_compute_global_address.sql.name]
}

resource "google_sql_database_instance" "harness" {
  name                = var.prefix
  database_version    = "POSTGRES_18"
  deletion_protection = true
  depends_on          = [google_service_networking_connection.sql]

  settings {
    tier                        = var.sql_tier
    availability_type           = "REGIONAL"
    deletion_protection_enabled = true

    backup_configuration {
      enabled                        = true
      point_in_time_recovery_enabled = true
    }

    ip_configuration {
      ipv4_enabled    = false
      private_network = google_compute_network.private.id
      ssl_mode        = "ENCRYPTED_ONLY"
    }
  }
}

resource "google_sql_database" "harness" {
  name     = "harness"
  instance = google_sql_database_instance.harness.name
}

resource "google_sql_database" "langfuse" {
  name     = "langfuse"
  instance = google_sql_database_instance.harness.name
}

resource "google_logging_project_bucket_config" "audit" {
  project        = var.project_id
  bucket_id      = "${var.prefix}-audit"
  location       = var.region
  retention_days = var.audit_retention_days
  locked         = true
  depends_on     = [google_project_service.apis]

  lifecycle {
    prevent_destroy = true
  }
}

resource "google_logging_project_sink" "audit" {
  name                   = "${var.prefix}-audit"
  destination            = "logging.googleapis.com/${google_logging_project_bucket_config.audit.id}"
  filter                 = "logName=\"projects/${var.project_id}/logs/harness-real-data-audit\""
  unique_writer_identity = false
}

resource "google_service_account" "harness" {
  account_id   = "${var.prefix}-run"
  display_name = "Harness Cloud Run"
}

resource "google_project_iam_member" "runtime" {
  project  = var.project_id
  for_each = toset(["roles/aiplatform.user", "roles/logging.logWriter"])
  role     = each.key
  member   = google_service_account.harness.member
}

locals {
  run_secret_ids = toset(concat([
    var.secret_ids.masking_key,
    var.secret_ids.postgres_dsn,
    var.secret_ids.langfuse_public_key,
    var.secret_ids.langfuse_secret_key,
  ], tolist(var.secret_ids.provider)))
}

resource "google_secret_manager_secret" "runtime" {
  for_each  = setunion(local.run_secret_ids, toset([var.secret_ids.langfuse_host_config]))
  secret_id = each.key
  replication {
    auto {}
  }
  depends_on = [google_project_service.apis]
}

resource "google_secret_manager_secret_iam_member" "runtime" {
  for_each  = local.run_secret_ids
  secret_id = google_secret_manager_secret.runtime[each.key].id
  role      = "roles/secretmanager.secretAccessor"
  member    = google_service_account.harness.member
}
