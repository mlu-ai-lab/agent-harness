variable "project_id" {
  type = string
}

variable "region" {
  type = string
}

variable "prefix" {
  description = "Short, unique set of names within this project."
  type        = string
  validation {
    condition     = can(regex("^[a-z][a-z0-9-]{1,17}[a-z0-9]$", var.prefix))
    error_message = "Use 3–19 lowercase letters, digits and hyphens."
  }
}

variable "subnet_cidr" {
  description = "Unused address range for the regional VPC subnet."
  type        = string
}

variable "sql_tier" {
  type = string
}

variable "audit_retention_days" {
  description = "Permanent retention period once the dedicated audit bucket locks."
  type        = number
  validation {
    condition     = var.audit_retention_days >= 1 && var.audit_retention_days <= 3650
    error_message = "Set a retention between 1 and 3650 days."
  }
}

variable "services_enabled" {
  description = "Enable the Cloud Run revisions after DB users and secret versions exist."
  type        = bool
  default     = false
}

variable "workload" {
  type = object({
    image             = string
    tenant            = string
    runner_group      = string
    admin_group       = string
    automation_emails = optional(set(string), [])
    model             = string
    agents_dir        = string
    bindings_module   = string
    retention_days    = optional(number, 30)
    max_instances     = number
    cpu               = string
    memory            = string
  })

  validation {
    condition = (
      can(regex("@sha256:[a-f0-9]{64}$", var.workload.image))
      && var.workload.runner_group != var.workload.admin_group
      && var.workload.retention_days > 0
      && var.workload.max_instances >= 1
    )
    error_message = "Use an image digest, distinct role groups and positive limits."
  }
}

variable "secret_ids" {
  description = "Bare Secret Manager IDs in this project. Runtime values are added separately."
  type = object({
    masking_key          = string
    postgres_dsn         = string
    langfuse_public_key  = string
    langfuse_secret_key  = string
    langfuse_host_config = string
    provider             = optional(set(string), [])
  })
}

variable "langfuse" {
  description = "Private Langfuse VM image and internal DNS settings."
  type = object({
    zone         = string
    machine_type = string
    image        = string
    disk_gb      = number
    dns_zone     = string
    private_fqdn = string
  })
}

variable "source_origins" {
  description = "Additional exact outbound origins for declared private data sources."
  type        = set(string)
  default     = []
}
