# Pre-deployment security review

Reviewed main at `15cda6f5` for [#374](https://github.com/mlu-ai-lab/agent-harness/issues/374). The review followed the security-review source-analysis methodology across the release code and used scripted providers, SQLite, Postgres and Docker for targeted tests. No live identity provider, secrets manager, E2B or Langfuse tenant was used.

| Finding | Severity | Disposition |
| --- | --- | --- |
| An HTTP fork can continue live using a different source principal | High | The fix checks the selected source run's tenant and user in PlainHost and LangGraphHost before reuse or live execution. [#383](https://github.com/mlu-ai-lab/agent-harness/issues/383) |
| Exact credential values resolved by application tools can enter persisted outcomes | High | The [tool boundary](../kernel/steps.py) removes matches from result JSON and errors before the ledger, model and observers receive them. [#384](https://github.com/mlu-ai-lab/agent-harness/issues/384) |
| HTTP request bodies have no application-level byte ceiling before parsing | Medium | Open. Enforce a gateway limit for the [HTTP API](../server/app.py) before external traffic and verify that it covers streamed requests and accommodates inline images. [#385](https://github.com/mlu-ai-lab/agent-harness/issues/385) |
| Raw transcripts remain in replay storage when exported run records are redacted | Medium | Open. Decide what the [recorder](../ports/replay.py) can retain and how to handle replay when sensitive input is removed. [#386](https://github.com/mlu-ai-lab/agent-harness/issues/386) |
| Discovered MCP writes rely on per-tool approval configuration | Medium | Open. For production, review each enabled [MCP catalog](../ports/mcp.py) and require explicit approval for external writes. [#387](https://github.com/mlu-ai-lab/agent-harness/issues/387) |
| Credential-bearing stdio MCP diagnostics can reach the server log | Medium | Open. Keep such integrations out of the deployment until their diagnostic output is isolated. [#388](https://github.com/mlu-ai-lab/agent-harness/issues/388) |
| Operator-created runs and HTTP runs share thread ownership in a mixed deployment | Medium | Open. Use the authenticated API for production starts and a separate database for local-only starts. [#391](https://github.com/mlu-ai-lab/agent-harness/issues/391) |
| Tenant callers can read a service-wide deletion count from the retention route | Low | Open. Limit the aggregate to operators or return a generic status. [#390](https://github.com/mlu-ai-lab/agent-harness/issues/390) |

## Boundaries checked

- **Tenant isolation and credentials.** Reviewed HTTP thread ownership, tenant-filtered reads, recording selection, user and tenant memory scopes, tenant-qualified credential handles, and MCP OAuth's caller-scoped state and sealed token storage.
- **Approvals and untrusted content.** Reviewed argument and run scope binding, stale decisions, recorded replay, approval gating and MCP annotation handling. The write gate follows trusted tool configuration. Pattern-based injection detection is advisory when set to warn.
- **Secrets.** Reviewed tool outcome filtering, record storage and export, Langfuse's opt-in trace content, memory writes and diagnostic paths. Keep trace content off until the deployment's data handling policy is confirmed. The credential filter covers exact values obtained through the tool context.
- **Sandbox.** Reviewed per-run sandboxes, workspace transfer, Docker network-off defaults and explicit approval for network-enabled commands and host file changes. Deployment-specific isolation and the live E2B environment remain unverified.
- **Authentication, webhooks and spend.** Reviewed configured OIDC verification, API key hashing and revocation, webhook signature and delivery deduplication, and model spend controls. Configure tenant and user spend limits and enforce ingress size and rate limits in the deployment.

The high-severity fixes must land before onboarding. The full-erasure decision remains a separate gate for real user data. [#367](https://github.com/mlu-ai-lab/agent-harness/issues/367)
