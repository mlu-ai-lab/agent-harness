# 0048 · MCP tools are non-idempotent writes unless configured, and pinned at run start

Status: proposed for Mi's review in the M1b spec PR, 2026-12-10 (M1b grilling)

- Every MCP tool is a non-idempotent `write` by default, so the ledger covers it and a crash mid-call gives `unknown_outcome`. Reason: an unknown remote tool may change something, and the safe default fails closed (invariant 9).
- Per-tool config in `mcp.yaml` (or `MCPServer.tools`) can mark a tool `read`, `write` or `irreversible`, `idempotent`, or `approval`. Reason: the agent author, who reviewed the tool, is the only trusted source of its risk.
- Server annotations (`readOnlyHint`, `destructiveHint`, `idempotentHint`) appear in `explain()` next to the configured risk and never change behaviour. Reason: annotations are untrusted input (invariant 12), but an author needs them to write the config.
- Each server's tool list is pinned at run start, in the agent's pin step, with the skills (C3). A tool added mid-run applies to the next run only; the pinned schemas enter the version stamp. Reason: a run must see the same world on resume (invariant 10).
- Credentials for a server come from the run's credential resolver, inside the durable step, per run. Reason: per-user credentials are never shared and never shown to the model (K6, S4).
- An agent that names an MCP server needs the ledger, and approvals if any configured tool needs approval; `make_agent` checks this at build time. Reason: the defaults are known at build, so fail-closed doesn't wait for the tool list.
- A tool name that clashes across servers or with a `@tool` fails at build time. Reason: prefixes are F21 (later), and a silent shadow would call the wrong tool.
- `mcp.yaml` is parsed through `features/skills.py`, the one `yaml` module. Reason: G2.

Open edges: tool name prefixes (F21, later).
