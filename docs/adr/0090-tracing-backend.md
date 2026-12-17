# 0090 · Tracing backend: OpenTelemetry GenAI, Langfuse Cloud for development, self-hosted later

Status: proposed for Mi's review in the M2 spec PR, 2026-12-17 (M2 grilling)

- Tracing stays backend-neutral: OpenTelemetry with the GenAI semantic conventions over OTLP/HTTP (P4, ADR 0047). Reason: any OTLP backend works, and the harness never imports a backend's SDK for traces.
- Development traces go to Langfuse Cloud; once real user data flows, a self-hosted Langfuse takes over. This closes #90 and resolves prd.md open question 5. Reason: the cloud needs no setup while data is synthetic; customer data stays on our infrastructure.
- Self-hosting Langfuse is a deployment job, not harness code. Reason: the harness only exports OTLP; where it goes is configuration.

Open edges: none.
