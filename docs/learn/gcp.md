# Run privately on Google Cloud

The [GCP deployment profile](../../deployments/gcp/server.py) enables real-data
mode for the harness HTTP API. It places the Cloud Run services, Cloud SQL,
Secret Manager, Cloud Logging and a private Langfuse host in one project.
The [infrastructure configuration](../../deployments/gcp/infra/versions.tf)
takes project-specific values as inputs.

The repository verifies the lifecycle with synthetic readers and stand-ins.
The GCP admin erase action returns a pending trace result while Langfuse
processes queued deletion. Schedule `POST /erasure/recheck` on the IAP admin
service with an identity authorized for that service. The job verifies trace
absence using the Observations v2 API, so select a Langfuse release that serves
that endpoint. Use one Langfuse project per deployment tenant and monitor the
audit log for `erasure_alert` events.
[Erasure operation and delay](production.md#how-does-an-admin-erase-a-reader-or-preserve-a-case) ·
[Langfuse trace deletion limitations](https://langfuse.com/docs/administration/data-deletion#trace-deletion-limitations)

## Private deployment inputs

| Input | What the operator supplies |
| --- | --- |
| Project and network | `project_id`, `region`, `prefix`, and an unused `subnet_cidr`. Choose a single region that supports your Vertex model and Cloud SQL configuration. Use a project inside your Google organization for group-restricted IAP and review inherited IAM and log routing. |
| Database | `sql_tier`, and separate database roles for the harness and Langfuse. Use the Cloud SQL private IP with TCP port 5432 and TLS. Configure the client to verify the server CA. The module creates the `harness` and `langfuse` databases. |
| IAP callers | `workload.tenant`, a runner Google Group and a distinct admin Google Group. The runner endpoint can also admit the explicitly supplied `automation_emails` service accounts through IAP. Grant membership in both groups to admins who also run agents. |
| Harness workload | A Python 3.14 container image pinned by digest, with the project installed using the `gcp` extra. Use a Python entrypoint. Add your agent directory and private bindings module to the image. Set `workload.agents_dir`, `bindings_module`, regional Gemini `model`, `cpu`, `memory`, and `max_instances`. The digest identifies the worker version. |
| Data sources | Export your declared `@tool` functions and `personal_sources` from the private bindings module. Export `outbound_destinations` for additional fixed origins and include those origins in the infrastructure input. Dynamic sources must check the serving policy at dispatch. |
| Secret references | Supply all five `secret_ids` and the set of provider secret IDs. Store the deployment masking key, TLS Postgres DSN, Langfuse project key pair and Langfuse host configuration as separate versions in Secret Manager. Provider IDs use `{kind}-{id}-{name}` for the existing run credential resolver. Vertex uses the Cloud Run service account rather than an API key. |
| Langfuse host | Set `langfuse.zone` in the selected region, `machine_type`, `disk_gb`, a versioned boot `image` in the project, a private `dns_zone` with trailing dot, and a `private_fqdn` inside the zone without trailing dot. The image must run the self-hosted stack, mount the `langfuse-data` disk and read its configuration secret using the VM service account. |
| Retention | Set the audit bucket's permanent `audit_retention_days`. Set `workload.retention_days` if full run records should expire sooner or later than 30 days. Schedule the existing authenticated retention action for your admin operator. |

Keep credentials and private values out of the image, repository and
infrastructure state. The profile uses secret references in the infrastructure
state and late retrieval at runtime. Keep the same masking key across all
revisions so erasure and reader lookup continue to find existing codes.

## Bootstrap order

1. Start with `services_enabled = false`. The module provisions the private network,
   database, audit sink, service identities and secret containers.
2. Provision the two database roles through a private administrative connection.
   Add secret versions using an approved secret management workflow. Use the
   private database IP reported by the module. Ensure the runtime and Langfuse
   host images both trust the relevant TLS certificate authorities.
3. Enable the workloads after the private image, accounts and secret versions
   are ready. Route runners and automation to the runner
   URL and administrators to the admin URL.

The Cloud Run application verifies the signed IAP header against its own
service audience. Group authorization happens in IAP. A token for the runner
service cannot grant access to the admin service.
[Google Cloud signed headers](https://docs.cloud.google.com/iap/docs/signed-headers-howto)

The Langfuse VM has a private address and a persistent data disk. Build its
image with version-pinned Langfuse web and worker services, ClickHouse, Redis,
object storage and an HTTPS frontend. Configure them for one private project,
with no external telemetry backends. The web listener serves OTLP/HTTP and API
requests on port 443 using a certificate trusted by the harness container.
The harness profile sends metadata spans. It saves the trace IDs of matching
sessions before removing their checkpoints, so the recheck can find spans that
arrive late. Keep Langfuse retention at or below the harness retention window
for metadata traces whose checkpoints the retention job removes. Keep any Langfuse administration
access on a private path.
[Langfuse self-hosting](https://langfuse.com/self-hosting)

## Destination allowlist

| Kind | Preset |
| --- | --- |
| Model | `https://<region>-aiplatform.googleapis.com`, with the configured Gemini model in the deployment project |
| Trace | `https://<private Langfuse FQDN>` |
| Storage | `postgresql://<Cloud SQL private IP>:5432` |
| Outbound | `https://logging.googleapis.com`, `https://secretmanager.googleapis.com`, `https://www.gstatic.com` for IAP signing keys, and explicit private source origins |

The preset covers the harness application. Apply VPC and organizational
controls to the runtime, source adapters, logging and Langfuse host to enforce
the same destination rules on infrastructure traffic. The dedicated audit sink
routes the coded audit log to a locked bucket in the project. Review other
project and inherited sinks before sending real data.
