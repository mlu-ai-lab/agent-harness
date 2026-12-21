output "cloud_sql_private_ip" {
  value = google_sql_database_instance.harness.private_ip_address
}

output "service_urls" {
  value = { for role, service in google_cloud_run_v2_service.harness : role => service.uri }
}

output "private_langfuse_origin" {
  value = local.allowlist.trace[0]
}
