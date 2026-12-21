locals {
  roles = var.services_enabled ? toset(["runner", "admin"]) : toset([])
  allowlist = {
    model   = ["https://${var.region}-aiplatform.googleapis.com"]
    trace   = ["https://${var.langfuse.private_fqdn}"]
    storage = ["postgresql://${google_sql_database_instance.harness.private_ip_address}:5432"]
    outbound = concat([
      "https://logging.googleapis.com",
      "https://secretmanager.googleapis.com",
      "https://www.gstatic.com",
    ], sort(tolist(var.source_origins)))
  }
  env = {
    GOOGLE_CLOUD_PROJECT             = var.project_id
    GOOGLE_CLOUD_LOCATION            = var.region
    GCP_TENANT                       = var.workload.tenant
    GCP_MASKING_KEY_SECRET           = var.secret_ids.masking_key
    GCP_LANGFUSE_ORIGIN              = local.allowlist.trace[0]
    GCP_BINDINGS_MODULE              = var.workload.bindings_module
    HARNESS_AGENTS_DIR               = var.workload.agents_dir
    HARNESS_MODEL                    = var.workload.model
    HARNESS_REAL_DATA                = "true"
    HARNESS_REAL_DATA_RETENTION_DAYS = tostring(var.workload.retention_days)
    HARNESS_DESTINATION_ALLOWLIST    = jsonencode(local.allowlist)
    HARNESS_CODE_VERSION             = try(split("@", var.workload.image)[1], "")
  }
  secret_env = {
    GCP_DATABASE        = var.secret_ids.postgres_dsn
    LANGFUSE_PUBLIC_KEY = var.secret_ids.langfuse_public_key
    LANGFUSE_SECRET_KEY = var.secret_ids.langfuse_secret_key
  }
}

resource "google_cloud_run_v2_service" "harness" {
  for_each            = local.roles
  name                = "${var.prefix}-${each.key}"
  location            = var.region
  ingress             = "INGRESS_TRAFFIC_ALL"
  iap_enabled         = true
  deletion_protection = true

  template {
    service_account = google_service_account.harness.email
    timeout         = "3600s"

    scaling {
      min_instance_count = each.key == "runner" ? 1 : 0
      max_instance_count = var.workload.max_instances
    }

    vpc_access {
      egress = "PRIVATE_RANGES_ONLY"
      network_interfaces {
        network    = google_compute_network.private.name
        subnetwork = google_compute_subnetwork.private.name
        tags       = ["${var.prefix}-run"]
      }
    }

    containers {
      image = var.workload.image
      args  = ["-m", "deployments.gcp"]

      resources {
        cpu_idle          = each.key != "runner"
        startup_cpu_boost = true
        limits = {
          cpu    = var.workload.cpu
          memory = var.workload.memory
        }
      }

      dynamic "env" {
        for_each = merge(local.env, {
          GCP_IAP_ROLE     = each.key
          GCP_IAP_AUDIENCE = "/projects/${data.google_project.current.number}/locations/${var.region}/services/${var.prefix}-${each.key}"
        })
        content {
          name  = env.key
          value = env.value
        }
      }

      dynamic "env" {
        for_each = local.secret_env
        content {
          name = env.key
          value_source {
            secret_key_ref {
              secret  = google_secret_manager_secret.runtime[env.value].secret_id
              version = "latest"
            }
          }
        }
      }
    }
  }

  depends_on = [
    google_project_service.apis,
    google_project_iam_member.runtime,
    google_secret_manager_secret_iam_member.runtime,
    google_logging_project_sink.audit,
  ]
}

resource "google_project_service_identity" "iap" {
  provider = google-beta
  project  = var.project_id
  service  = google_project_service.apis["iap.googleapis.com"].service
}

resource "google_cloud_run_v2_service_iam_binding" "iap" {
  for_each = google_cloud_run_v2_service.harness
  name     = each.value.name
  location = each.value.location
  role     = "roles/run.invoker"
  members  = [google_project_service_identity.iap.member]
}

resource "google_iap_web_cloud_run_service_iam_binding" "groups" {
  for_each               = google_cloud_run_v2_service.harness
  location               = each.value.location
  cloud_run_service_name = each.value.name
  role                   = "roles/iap.httpsResourceAccessor"
  members = each.key == "admin" ? ["group:${var.workload.admin_group}"] : concat(
    ["group:${var.workload.runner_group}"],
    [for email in var.workload.automation_emails : "serviceAccount:${email}"],
  )
}
