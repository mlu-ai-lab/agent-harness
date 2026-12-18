# 0132 · Apply spend limits in the durable model step

Status: proposed for Mi's review in #223, 2026-12-18

- Recheck every configured window before sending a model request, and let a hard ceiling take priority over every soft threshold. This bounds admission while allowing already admitted requests to finish.
- Reject batches with several model calls when F8 is enabled. Like K11, one admission per agent bounds the number of calls that can already be in flight when a window fills.
- Keep each check that asks and its F9 answer in the model step's history. After an allowance or an expired answer, check again against live spend. One saved question carries one quoted amount and UTC period.
- Give every physical send a fenced mark with its UTC period and save its exact usage as soon as it returns. If the send's answer is lost, the next attempt posts that price or uses K11's ceiling or basis, then checks the limits again. The original attempt token prevents a second charge if the earlier write committed.
- Apply each answer as a delta under the run-scoped question token. A question answered after rollover affects the period shown when it was asked.
- Key user windows by tenant and user when both are supplied. The same identity string can occur in multiple tenants.
- Use the pinned Harness batch stores via ports/harness.py. Let Postgres migrations install the pinned table layout and use the host's psycopg pool and fence. SQLite applies every delta and token in one fenced transaction.
- Stamp counters and replay markers with the run context's tenant (S3). Postgres uses a transaction-local default so the pinned store can keep its existing inserts. SQLite passes the tenant explicitly.
- Record whether the run started with a spend guard. Resuming a metered run requires a guard, while existing unmetered executions keep their saved step layout.
- Replay through the recorded model outcomes with the spend guard absent. Completed runs can replay even when their live windows have since closed.
- Stop admitting calls against a window with unpriced usage until rollover. Continuing on an unknown dollar total would make the hard ceiling unenforceable. An unanswered call with neither a provider ceiling nor an established K11 basis also fails the run.
- With `HARNESS_SPEND` set, the shell supplies the local account as the user and `local` as the tenant for `just run`. The server uses its authenticated run context. The D3 resume path loads the same spend policy and uses the persisted run context.
- Keep window counters and replay markers through recovery and retention of the run's decisions. The currently pinned upstream stores require a finite token horizon, so their adapters use 1,000 years for accounting entries without an explicit TTL.

The model covers admission at both ceilings and replay of an allowance through a crash and UTC rollover. Its mutants bypass the check or apply the same allowance repeatedly.
