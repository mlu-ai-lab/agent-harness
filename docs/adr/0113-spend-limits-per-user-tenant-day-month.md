# 0113 · Spend limits per user and tenant, per day and month: counted with Harness spend stores, a pause to ask at the limit, a hard ceiling

Status: proposed for Mi's review in the M3 spec PR, 2026-12-17 (M3 grilling, decision Q3). The kernel part is #223's (arena), which writes its own ADR for the as-built design (invariant 17).

- Limits apply per user and per tenant, per UTC day and per UTC month (F8, #223), beside K11's per-run caps (`max_cost_usd`, `budget_usd`), which don't change. Reason: a per-run cap can't stop a hundred runs in a day.
- Spend is counted with pydantic-ai-harness's spend stores (`spend_limits`: the `SpendStore` protocol, `PostgresSpendStore`, `InMemorySpendStore`, day and month window keys, idempotent entries), adapted in `ports/harness.py`, with a SQLite twin of the protocol for local runs. Each model call's cost (its usage plus any lost-call charge) is added inside the model's durable step, once per step and attempt. Reason: borrowed windows and idempotent adds, outside Pydantic AI's loop (ADR 0069); inside the step so a re-run never counts one call twice (invariant 3).
- When a window reaches its limit, the run pauses at its next model call with a question, "limit reached; allow $X more?", through the same pause and store as approvals (F9, ADR 0076). Allow records the allowance once and the call goes ahead; stop ends the run `stopped` with error `spend limit reached` (`just run`'s reason `spend`). `$X` defaults to half the limit (bot-decided). Reason: the owner wants a human to decide, not a run that dies mid-investigation, and one pause mechanism means one crash story.
- A hard ceiling, by default 2x the limit, always stops the run, with no question. Reason: an allowance answered carelessly, or by the run's own user, still has a bound.
- It is a question (`Question`, F9), not an approval: invariant 7 binds approvals to one exact tool call, and a spend allowance is about a window, not a call. Reason: keeps invariant 7's meaning intact.
- Calls in flight can overshoot a limit by at most one model call per running agent, as with K11; `just formal` gains the property that no model call starts with a window at or over its ceiling and that an allowance applies once. Reason: invariant 17; the cost-cap model already holds the shape.
- Rejected: failing the run at the limit (Harness's own `SpendLimitExceeded`). Reason: the owner chose a pause.

Open edges:
1. Who may allow spend past a tenant's limit: today, whoever answers the run's questions, so a user can approve their own tenant's overage up to the ceiling (prd.md open question 8; #230).
