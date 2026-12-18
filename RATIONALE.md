# #53 leases with fencing takeover: rationale (candidate c1, Claude Opus)

## Design

**The table.** `run_leases` has one row per thread:
`(thread_id PK, run_id, code_version, queued, worker, token, expires_at)`. `queued` means a claim
may take it now. A held lease has `worker`, `token` and `expires_at` set (`expires_at` comes from
the store's `Clock`). A released lease has all three cleared, so a paused run's row sits idle
until `enqueue` sets `queued` again.

- `claim`: `SELECT ... WHERE code_version = ? AND ((token IS NULL AND queued) OR expires_at <= now)
  LIMIT 1 FOR UPDATE SKIP LOCKED`. In the same transaction it bumps `thread_fences` (the same
  `_BUMP` upsert `PostgresThreadLock.acquire` now shares) and writes the new token into the row.
  **The lease token is the fence token.**
- `renew`: `UPDATE ... SET expires_at WHERE token = lease.token AND token = thread_fences.token`.
  If no row matches it raises `StaleFence`. A lease that expired with nobody taking it still
  renews.
- `release`: clears the holder `WHERE token = lease.token`. A stale release matches nothing.
- `enqueue`: an upsert that sets `queued` and leaves a held lease held. This covers an answer
  that arrives between a pause and the holder's release.

**How the run request and run id reach the worker.** `submit` calls `LangGraphHost.queue`. That
method is additive: it runs `start`'s checks (unknown agent, cap, `timeout_s` → #177), makes the
run id and saves a `RunRequest` (agent, task, cap, context, code version, run id) in a new
`run_requests` table (`contract/runs.py` protocol, `PostgresRunRequests`, `Backend.requests`).
Then `submit` calls `leases.enqueue(thread, run_id, code_version)` and returns the run id.

The worker never reads the request. It needs only its `Lease` and its host. That matters
because X7's `LoggedLeases` exposes just the four protocol methods.

`answer` calls the additive `LangGraphHost.deliver`. It reads the open interrupts and saves the
answers in the answer store `resume` already reads (with their arrival time, C2), then returns
the run's request. `answer` takes the run's code version from that request and calls `enqueue`
again.

**How the fence reaches the host.** The worker runs `host.resume(thread_id, {})` inside
`leased(lease)`. This is a `ContextVar` in `contract/leases.py`, the twin of `fenced`. Inside it:

- `LangGraphHost._execution` takes no advisory lock. It puts `Fence(thread_id, lease.token)` in
  force.
- `_resume` compares the thread's saved run with `lease.run_id`. The saved run is a finished
  run's output, or an unfinished run's `__start__` input in its checkpoint.
  - If they differ (nothing saved, or an earlier run finished), it starts the queued request
    under the queued run id. It does this through `_begin`, the body split out of `_start`.
  - If they match, it resumes. This covers a takeover after a kill and an answered pause.
  - A run that already finished gives "no run to resume", so nothing runs twice.

Direct `start`/`resume` callers are unchanged: they still acquire the lock.

**The worker.** `serve` (drain → `NotImplementedError("#56: ...")`) claims under the name
`worker-<hex>` and polls every 0.2 s when idle. For each run:

1. It starts a renew task that renews every `renew_s`. On `StaleFence` the task stops renewing.
2. It awaits `resume`.
3. It releases the lease, unless the host raised `StaleFence`. Then the run is another worker's,
   so it abandons the lease and releases nothing.

"Stops starting new steps": every step's first action is a fenced write (it counts its attempt),
and the takeover bumped the token.

**Pool lifetime.** DB11's `Seen(gated_harness(...).host)` keeps only the host. Since DB10 (#202,
merged after T0) the harness's finalizer closed the shared pool as soon as the harness was
collected, under a live host. The finalizer now follows `harness.host`. That is a two-line
change in `agents/harness.py`.

**Additive, not public.** These are all additive, and no section-7 signature changed:

- `LangGraphHost.queue` and `deliver`. `server/worker.py` reaches them through a private
  `_Queue` protocol and a `cast`, because a worker's host is a LangGraphHost on Postgres.
- `leased`/`held` in `contract/leases.py`.
- `RunRequest`/`RunRequests` in `contract/runs.py`.
- `PostgresRunRequests` and `Backend.requests`.
- `PostgresLeaseStore` now subclasses `_Store`. Its `__init__` signature is unchanged; it
  migrates on open.

**Migration.** Two appended `_LATER` changes: `run_leases` and `run_requests`.

**Formal.** `Ledger.tla` gains these:

- `Leases`.
- `Expire`: a lease ends while its holder runs.
- `Renew`: only when no claim came since.
- `LeaseIsCurrent`.

The claim is `StepStarts`. A new check, `ledger-lease`, holds every promise except
`SingleLiveExecution`. New mutants:

- `lease-takeover-without-token` breaks `RetryableMeansNothingSent`.
- `lease-token-not-fence-token` breaks `RetryableMeansNothingSent`.
- `renew-ignores-token` breaks `LeaseIsCurrent`.

`lock-released-while-running` is unchanged and still breaks `ledger-overlap`, which has no token.

## Alternatives rejected

- **The worker also takes the advisory lock.** A frozen holder keeps it, so X7's stalled holder
  never gets taken over. This is the T0 stand-in's failure.
- **Extra `Host.start` options (run id, fence).** That changes a section-7 signature. A context
  var is already how the fence travels (ADR 0060).
- **A lease counter separate from the fence token.** It means two numbers to keep in step. The
  `lease-token-not-fence-token` mutant shows the harm.
- **The request in `run_leases`.** `enqueue` has no place for it, and the worker's lease store
  is only the protocol.
- **The worker reads the request and chooses `start` or `resume`.** The worker would need the
  host's saved state anyway: a killed first holder may or may not have saved the input. So the
  host decides, in one path.
- **The stamp log's run id as "has this run started".** It is written before the input
  checkpoint, so a kill between them would lose the run.
- **`submit` writes the input checkpoint so that every claim resumes.** LangGraph's functional
  API saves the input only by running the entrypoint.
- **Cancelling the run, or a local deadline check at step start, when renewal fails.**
  `_drained` shields runs from their caller's cancellation, and K10 owns cancellation. A local
  timer adds state shared between the worker and the host, and it still can't close the window
  (clock skew; the check isn't atomic with the claim). The fence already refuses every write
  after the takeover.
- **Deleting the lease row on release.** An answer arriving before the release would then be
  lost. Keeping the row with `queued` handles that with no extra state.
- **Editing the test kit.** Not needed. The only protected-test edits are the removed xfail
  markers, plus the now-unused `stub_xfail` import in `tests/contract/test_leases.py`.

## Verification (TEST_DATABASE_URL set, final commit)

- `uv run pytest -q tests/contract/test_leases.py tests/crash/test_workers.py tests/spec/test_workers.py`:
  **10 passed, 2 xfailed** (92 s). The 10 are DB11's 6 and X7's 4 (batch, sandbox reattached,
  sandbox rebuilt, stalled holder). X19 and U67 are still strict-xfail on #56.
- `just check`: exit 0.
  - ruff check and format check passed.
  - ty passed.
  - Arch/layers passed.
  - Fast suites: **1105 passed, 4 skipped, 137 xfailed**.
  - Crash suite: **83 passed, 15 xfailed**.
- `just formal`: **all results match checks.toml**.
  - `ledger-lease` holds TypeOK, AtMostOnce, RetryableMeansNothingSent, BrainSeesLedger,
    DoneIsFinal, StaleFenceNeverWrites and LeaseIsCurrent (74,530 states).
  - All 38 mutants are caught, including the 3 new ones.
  - `lock-released-while-running` still breaks `RetryableMeansNothingSent` on `ledger-overlap`.
  - Coverage is synced. `contract/leases.py` and `server/worker.py` are now covered files.
- J5 `verify.py drive workers`: **PASS workers.postgres**. w1 exited 9; claims w1 (token 1) then
  w2 (token 2) on one run id; the run is done with "a b"; `step:b` ran 2 times, `step:a` and each
  model call once.
- New unit tests: `tests/unit/test_lease_store.py` (6) and `tests/unit/test_worker.py` (7). All
  pass, and `test_worker.py` passed 5 runs in a row.
  - One first-draft check counted every advisory lock on the shared server. It hung when another
    process held one. It now checks this schema's thread lock and always releases the blocked
    tool in `finally`.

## Left undone

- #123 stays open; ADR 0106 says how leases widen its window.
- Draining, `NoWorker` and the server runner as a worker belong to #56 and a follow-up.
- A host error other than `StaleFence` releases the lease rather than retrying the run. This is
  an open edge in ADR 0106. I could not open GitHub issues from the arena.
- `just verify` (all journeys) was not run. Only J5 was run.
