# 0201 · Scope retention job counts to operators

Owner decision, 2026-12-20 (#390). Tenant-facing callers receive `{"status": "ok"}`. Configured operators also receive the total number of runs deleted. Reason: service-wide counts reveal activity across tenants.

`create_app(retention_operators=...)` lists exact verified tenant and user ID pairs and defaults to an empty list. Existing scheduler API keys and OIDC credentials can identify an operator. Reason: a tenant role or a matching username in a different tenant cannot grant operator access.

This replaces the response contract in ADR 0140. The existing authenticated trigger, schedule, retention windows and audit behavior still apply.
