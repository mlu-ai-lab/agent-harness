# 0198 · Require approval for production MCP writes

Owner decision, 2026-12-20 (#387). Tenant-scoped runs require approval for MCP writes and irreversible tools. Postgres also enables the policy for tenantless runs by default, and embedded deployments can enable it with `mcp_require_write_approval=True`. Reason: an unreviewed catalog can introduce a mutating tool at any time.

A server's `safe_tools` setting lists exact tool names reviewed to execute without approval. Explicit per-tool approval still applies. Server annotations remain display-only. Reason: exemptions come from trusted deployment configuration.

New runs pin the effective approval policy. A live call with an older ungated write pin is refused when the current policy requires approval. Reason: an existing pin cannot authorize the new policy to be skipped.
