# 0009 · The tool step: attempts, ledger, retries and error classification

Status: proposed for Mi's review in #4, 2026-12-09

- `kernel/steps.py` holds `ToolStep`, the body of every tool's durable step; hosts call it inside the step they save. Reason: LangGraphHost (#8) reuses the same K5/C1 semantics instead of reimplementing them, as ADR 0006 did for the pure stages.
- `idempotency_key(scope)` is a function in `kernel/ids.py`, next to `RunScope`. Reason: the host builds `ToolContext` before any extension runs, and a function leaves the serialised `RunScope` unchanged.
- A host's first action in every step (model, tool, human) is `AttemptStore.increment(scope)`, once per step entry; that number is `ToolContext.attempt`, and in-step retries share it. Reason: one number per physical step entry keeps each path's attempts consecutive (1, 2, …) across crashes and pauses, which observers (#10) rely on.
- An innermost boundary wrapper, below every extension, enforces `timeout_s`, turns `TimeoutError`, other exceptions and non-JSON results into `ToolFailure`, and is the only retry loop. Reason: invariant 13; the ledger sees one classified outcome and stores a non-JSON result as done like any `permanent`.
- The boundary retries `retryable` up to `max_attempts` only for a read or a failure with `nothing_sent`. Reason: those are the only repeats that can't duplicate a side effect, and the ledger's claim stays held across them.
- A timeout or an unexpected exception is `unknown_outcome` for `write`/`irreversible` tools; for `read` tools a timeout is `retryable` and any other exception `permanent`. Reason: the harness can't know whether the request was sent (K5).
- The ledger claims the key (`started`) before the tool runs and clears it only for its own fresh claim when the final failure is `retryable` with `nothing_sent`. Reason: a replay that sends nothing can't prove an earlier attempt sent nothing.
- On a write, any other `retryable` becomes `unknown_outcome` and the key stays `started`, even for an idempotent tool. Reason: a model's retry is a new effect with a new key, so the service couldn't dedupe it.
- Read tools pass through the ledger untouched. Reason: they have no side effect to protect, and a read timeout must stay `retryable` (U8).
- `LedgerStore.start` raises `KeyError` if the key exists; `finish` and `clear` only touch `started` rows. Reason: two workers can't both claim a key, and a done entry is never overwritten or cleared.
- SQLite stores reuse `_connect` (WAL, busy timeout) with one short-lived autocommit connection per operation; `ledger(key, status, result JSON)` and `attempts(thread_id, run_id, path, attempt)` with an atomic upsert `RETURNING`. Reason: each statement is atomic, so sibling calls, threads and a replaying process share no connection or lock.
- `PlainHost` counts attempts only when given an `AttemptStore`; without one every step is attempt 1. Reason: PlainHost has no durability, so each step runs once per process.
