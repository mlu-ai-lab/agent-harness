mock_provider "google" {
  mock_data "google_project" {
    defaults = { number = "123456789012" }
  }

  mock_resource "google_service_account" {
    defaults = {
      member = "serviceAccount:mock@synthetic-test.iam.gserviceaccount.com"
      email  = "mock@synthetic-test.iam.gserviceaccount.com"
    }
  }

  mock_resource "google_compute_network" {
    defaults = { id = "projects/synthetic-test/global/networks/fixture" }
  }

  mock_resource "google_sql_database_instance" {
    defaults = { private_ip_address = "10.10.0.2" }
  }

  mock_resource "google_logging_project_bucket_config" {
    defaults = { id = "projects/synthetic-test/locations/us-central1/buckets/fixture-audit" }
  }
}

mock_provider "google-beta" {
  mock_resource "google_project_service_identity" {
    defaults = { member = "serviceAccount:service-123456789012@gcp-sa-iap.iam.gserviceaccount.com" }
  }
}

variables {
  project_id           = "synthetic-test"
  region               = "us-central1"
  prefix               = "fixture"
  subnet_cidr          = "10.20.0.0/24"
  sql_tier             = "db-custom-2-7680"
  audit_retention_days = 365
  workload = {
    image           = "us-central1-docker.pkg.dev/synthetic-test/harness/service@sha256:dddddddddddddddddddddddddddddddddddddddddddddddddddddddddddddddd"
    tenant          = "fixture"
    runner_group    = "runners@example.test"
    admin_group     = "admins@example.test"
    model           = "gemini-test"
    agents_dir      = "/app/agents"
    bindings_module = "fixture_bindings"
    max_instances   = 2
    cpu             = "2"
    memory          = "1Gi"
  }
  langfuse = {
    zone         = "us-central1-a"
    machine_type = "e2-standard-4"
    image        = "projects/synthetic-test/global/images/langfuse"
    disk_gb      = 100
    dns_zone     = "fixture.test."
    private_fqdn = "traces.fixture.test"
  }
  secret_ids = {
    masking_key          = "mask-key"
    postgres_dsn         = "postgres-dsn"
    langfuse_public_key  = "trace-public"
    langfuse_secret_key  = "trace-secret"
    langfuse_host_config = "trace-host-config"
    provider             = ["tenant-fixture-data-provider"]
  }
}

run "bootstrap" {
  command = plan

  assert {
    condition     = length(google_cloud_run_v2_service.harness) == 0 && length(google_compute_instance.langfuse) == 0
    error_message = "Wait for private secret versions and database credentials before starting workloads."
  }
}

run "private_profile" {
  command = plan
  variables {
    services_enabled = true
  }

  assert {
    condition = alltrue([
      for role, service in google_cloud_run_v2_service.harness :
      service.iap_enabled &&
      toset(google_iap_web_cloud_run_service_iam_binding.groups[role].members) ==
      toset(role == "admin" ? ["group:admins@example.test"] : ["group:runners@example.test"])
    ])
    error_message = "Each Cloud Run audience must require its corresponding IAP group."
  }

  assert {
    condition = (
      google_logging_project_bucket_config.audit.locked &&
      google_logging_project_bucket_config.audit.retention_days == 365 &&
      google_logging_project_sink.audit.destination == "logging.googleapis.com/projects/synthetic-test/locations/us-central1/buckets/fixture-audit" &&
      google_logging_project_sink.audit.filter == "logName=\"projects/synthetic-test/logs/harness-real-data-audit\""
    )
    error_message = "The coded audit log must route to the locked project bucket."
  }

  assert {
    condition = (
      !google_sql_database_instance.harness.settings[0].ip_configuration[0].ipv4_enabled &&
      length(google_compute_instance.langfuse[0].network_interface[0].access_config) == 0 &&
      toset(local.allowlist.storage) == toset(["postgresql://10.10.0.2:5432"]) &&
      local.allowlist.trace == ["https://traces.fixture.test"]
    )
    error_message = "The database and trace endpoints must be private and in the preset."
  }

  assert {
    condition = alltrue([
      for service in google_cloud_run_v2_service.harness : alltrue([
        for env in service.template[0].containers[0].env :
        env.name != "GCP_DATABASE" || length(env.value_source) == 1
      ])
    ])
    error_message = "The database credential must come from a Secret Manager reference."
  }
}
