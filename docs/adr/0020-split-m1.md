# 0020 · M1 splits into M1a (real models) and M1b (storage and visibility)

Status: proposed for Mi's review in the M1a spec PR, 2026-12-10 (M1a grilling)

- M1a is P6 (message parts), P1 (Claude via Vertex), P5, P2, A3, K9, E2 (record, replay, one change) and K11 (cost cap). It is done when an agent answers through a real Claude model and that run replays from its recording with zero live calls. Reason: real model calls and replay are what the first agent needs next, and they don't depend on Postgres or tracing.
- M1b is Postgres for every store, P4 (OpenTelemetry to Langfuse, X8), P3 (MCP), K6 (run context), T3, T5 and per-user and per-tenant budgets (F8). It is done when the crash suite passes on Postgres and traces stay correct across crashes. Reason: storage and tracing share one proof, the crash suite on the production store.
- T5 goes to M1b, though the grilling didn't place it. Reason: Renovate PRs are gated on the T3 conformance tests, which finish in M1b.
- Each half starts with its own T0. Reason: tests stay written first by a different agent (section 8).
