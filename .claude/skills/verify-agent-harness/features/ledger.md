# Write tools across a crash (ledger)

A `write` or `irreversible` tool whose process is killed right after the external service committed, and whose step is then resumed in a fresh process, never runs its side effect twice. The ledger claims the idempotency key (`started`) before the tool runs. On resume, a non-idempotent tool is not called again and returns `unknown_outcome`. An idempotent tool reruns with the same key, so the service dedupes it (C1, K5, inv 6, U8, U33, X3).

## Sub-features

- `ledger-claim` writes the key as `started` before the tool runs, so a kill after the commit leaves it `started`.
- `ledger-irreversible` resumes a non-idempotent `irreversible` tool as `unknown_outcome` without calling it, and the key stays `started`.
- `ledger-idempotent` resumes an idempotent `write` tool with the same 64-char key and attempt 2. The service sees two calls and keeps one action, and the key ends `done` with the tool's value.

## How to get to it (user POV)

- An agent with a write tool is built with `make_agent(brain, extensions=[LedgerExtension(SQLiteLedgerStore(path))])`. Without the ledger, `make_agent` raises `FailClosed` (see [fail-closed](./fail-closed.md)).
- A durable runtime saves the run id before any effect, counts each step's attempt first (`SQLiteAttemptStore`), and on resume re-enters the tool's step with the same run scope.

## Driving it with verify.py

Preconditions:

- `$V doctor` shows `implemented` for `SQLiteLedgerStore`, `SQLiteAttemptStore` and `LedgerExtension` (ticket #4).

- **Irreversible.** Run `$V drive ledger --variant irreversible`. Step `run` sets `CRASH_AT=ledger.after_commit` and exits 9 after the service committed. Step `resume` runs in a fresh process. Expect `PASS ledger.irreversible`. `service.sqlite.json` has one row in `calls` and one in `actions`, `harness.sqlite.json` has the key `started`, and the resume result is `unknown_outcome` at attempt 2.
- **Idempotent.** Run `$V drive ledger --variant idempotent`. Expect `PASS ledger.idempotent`. `calls` holds the same key twice, `actions` one row, and the ledger row is `done` with `"paused spring_promo"`.
- **Proof.** `$VERIFY_ROOT/<run-id>/evidence/ledger.<variant>/`: `step-01-run.json` (exit 9), `step-02-resume.json` (result, attempt, ledger entry), `scratch/service.sqlite.json`, `scratch/harness.sqlite.json`, `scratch/tool-calls.jsonl` (key and attempt of each call that reached the service).

## Gotchas

- No public host can resume a crashed step yet: `LangGraphHost` is a stub until #8, and `PlainHost` keeps no checkpoints and makes a new run id on every `start`. Until then `drive.py ledger` plays the durable runtime. It saves the run id in `run.json` before the effect, counts the attempt with `SQLiteAttemptStore`, and runs the tool through `kernel.steps.ToolStep`, the step body both hosts call (ADR 0009). When #8 lands, drive this through `LangGraphHost` and keep the checks.
- The journey must fail against a broken ledger. With the ledger bypassed, both variants FAIL. With the `started` check disabled, `irreversible` FAILs (the service is called twice). When a success is never recorded, `idempotent` FAILs (the key never reaches `done`). Rerun those mutants after any change to the checks.
- `actions` alone can't prove "ran once": `FakeService` dedupes on the key, so a second call with the same key keeps one action. The non-idempotent check reads `calls`.
