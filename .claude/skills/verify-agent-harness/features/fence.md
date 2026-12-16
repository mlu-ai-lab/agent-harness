# One execution per thread (the fence)

While one process runs a thread, any other `start` or `resume` on it gets `ThreadBusy`, on SQLite (a `flock`) and on Postgres (a session advisory lock). Each execution that takes the thread bumps its fencing token by one, and every write checks it (C6, ADR 0050, ADR 0060).

## Sub-features

- `fence-sqlite`, `fence-postgres`: `busy` starts a holder process whose `wait` tool blocks until `scratch/release` exists, calls `harness.run` on the same thread while it waits, then releases it and runs the thread once more. `tokens` reads `thread_fences`.
- Checks: the second caller got `ThreadBusy`; the holder's run and the later run both finish; the tool ran once in each of two processes; the token is 2 (the refused caller bumped nothing).

## How to get to it (user POV)

- Run the same thread from two processes on `runtime="langgraph"`; catch `contract.fence.ThreadBusy` in the second.

## Driving it with verify.py

Preconditions:

- For `postgres`: `just postgres` and `TEST_DATABASE_URL`, as for the `postgres` journey.

- Run `$V drive fence`. Expect `PASS fence.sqlite` and `PASS fence.postgres`.
- **Proof.** `evidence/fence.<variant>/step-01-busy.json` holds the `ThreadBusy` message and both runs; `step-02-tokens.json` the token.

## Gotchas

- A stale holder (a Postgres lock dropped while its process runs on) is covered by `tests/unit/test_fence.py` and the formal `ledger-lock-lost` check, not here: killing another session's lock on a shared server could hit other runs.
