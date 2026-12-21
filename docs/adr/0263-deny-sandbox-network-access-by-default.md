# 0263 · Deny OS-level sandbox network access by default

Status: proposed for Mi’s review (OS-level sandbox, 21 December 2026).

The OS-level sandbox has an empty domain allowlist by default, which denies network access. An agent can configure the domains its sandbox may reach. Refuse connections to every other domain and record refusals in the audit trail when auditing is enabled. The allowlist governs reachability. The existing approval and replay rules for effects outside the sandbox apply as described in [ADR 0070](0070-sandbox.md) and [ADR 0096](0096-contained-risk-and-the-run-sandbox.md).

Reason: Agents need an explicit setting to reach external domains, and operators need a record of refused connections when auditing is on.

Tickets: [#469](https://github.com/mlu-ai-lab/agent-harness/issues/469), [#471](https://github.com/mlu-ai-lab/agent-harness/issues/471).
