resource "google_service_account" "langfuse" {
  account_id   = "${var.prefix}-trace"
  display_name = "Private Langfuse host"
}

resource "google_secret_manager_secret_iam_member" "langfuse" {
  secret_id = google_secret_manager_secret.runtime[var.secret_ids.langfuse_host_config].id
  role      = "roles/secretmanager.secretAccessor"
  member    = google_service_account.langfuse.member
}

resource "google_compute_disk" "langfuse" {
  name = "${var.prefix}-trace-data"
  zone = var.langfuse.zone
  type = "pd-balanced"
  size = var.langfuse.disk_gb

  lifecycle {
    prevent_destroy = true
  }

  depends_on = [google_project_service.apis]
}

resource "google_compute_instance" "langfuse" {
  count        = var.services_enabled ? 1 : 0
  name         = "${var.prefix}-trace"
  zone         = var.langfuse.zone
  machine_type = var.langfuse.machine_type
  tags         = ["${var.prefix}-trace"]

  boot_disk {
    initialize_params {
      image = var.langfuse.image
    }
  }

  attached_disk {
    source      = google_compute_disk.langfuse.id
    device_name = "langfuse-data"
  }

  network_interface {
    subnetwork = google_compute_subnetwork.private.id
  }

  service_account {
    email  = google_service_account.langfuse.email
    scopes = ["cloud-platform"]
  }

  metadata = {
    enable-oslogin            = "TRUE"
    langfuse-config-secret-id = var.secret_ids.langfuse_host_config
    langfuse-private-fqdn     = var.langfuse.private_fqdn
  }
  shielded_instance_config {
    enable_secure_boot = true
  }
  depends_on = [google_secret_manager_secret_iam_member.langfuse]
}

resource "google_compute_firewall" "langfuse" {
  name        = "${var.prefix}-trace"
  network     = google_compute_network.private.name
  source_tags = ["${var.prefix}-run"]
  target_tags = ["${var.prefix}-trace"]

  allow {
    protocol = "tcp"
    ports    = ["443"]
  }
}

resource "google_dns_managed_zone" "private" {
  name       = "${var.prefix}-private"
  dns_name   = var.langfuse.dns_zone
  visibility = "private"
  private_visibility_config {
    networks {
      network_url = google_compute_network.private.id
    }
  }
}

resource "google_dns_record_set" "langfuse" {
  count        = var.services_enabled ? 1 : 0
  managed_zone = google_dns_managed_zone.private.name
  name         = "${var.langfuse.private_fqdn}."
  type         = "A"
  ttl          = 60
  rrdatas      = [google_compute_instance.langfuse[0].network_interface[0].network_ip]
}
