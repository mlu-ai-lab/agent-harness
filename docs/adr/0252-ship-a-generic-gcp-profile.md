# 0252 · Ship a generic GCP profile

Status: proposed for Mi’s review (R1, 20 December 2026).

The generic GCP profile uses Cloud Run, Cloud SQL, group-restricted IAP sign-in, Secret Manager for the masking key and provider credentials, Cloud Logging with locked audit retention, and self-hosted Langfuse. Document the profile's real-data allowlist preset and the settings each private deployment supplies. Keep these choices inside the profile and keep the harness vendor-neutral. The GCP and Mac mini profiles pass the same deployment contract in CI with stand-ins.

Reason: Private deployments can supply their own project settings and reuse the same harness and deployment contract.

Tickets: [#460](https://github.com/mlu-ai-lab/agent-harness/issues/460), [#466](https://github.com/mlu-ai-lab/agent-harness/issues/466).
