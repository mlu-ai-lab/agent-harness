---
name: formal-verify
description: Model-check the harness's side-effect promises with TLA+ (TLC) through `just formal`. Today it covers the idempotency ledger (no write or irreversible tool call takes effect twice, whichever step a crash or retry hits), the AG-UI outbox (a UI tailing it gets each event once, across kills, segments and runs on one thread) and the cost cap (no model call starts over its agent's budget, concurrent children's shares never sum above what is left, and calls lost to kills are charged before their step calls again, so the provider bills within the bound). Use when a change touches contract/ledger.py, contract/outbox.py, the ledger or outbox in contract/sqlite.py or ports/postgres.py, kernel/steps.py (ToolStep, _Boundary, dispatch_child), contract/agent.py (AgentStep), contract/model_step.py (ModelStep), contract/events.py (event keys), kernel/agent.py (run_agent), kernel/gate.py (_Gate), kernel/subagents.py (shares, cost_shares), contract/fence.py or the thread locks and fenced transactions in contract/sqlite.py and ports/postgres.py, contract/charges.py or the durable call marks (SQLiteCallMarks, PostgresCallMarks), idempotency keys, segments, or how a runtime replays a durable step. Also use to add the next property (approvals, sub-agents).
---

# Formal verification of the ledger, the outbox and the cost cap

Tests check the crash points someone thought to write. This skill checks every order of steps in a small TLA+ model of one tool call. The model covers a crash between any two store operations, every outcome the tool can return, and every `max_attempts` up to 3. It checks both idempotent and non-idempotent tools. A second model, `models/Outbox.tla`, covers the AG-UI outbox of one thread: two runs, segments from pauses and kills, steps that write events concurrently, and a UI that tails the outbox. A third, `models/CostCap.tla`, covers the cost cap of one run: a root agent and its concurrent children, model calls whose cost is known only when they return, kills at any point, and the durable marks that charge a call a kill lost. TLC, the TLA+ model checker, explores all of those orders and reports the shortest path to any broken promise.

All commands run from the repo root.

## The promises

Each property is a definition in `models/Ledger.tla`. "Breaks" means a user is harmed in the way the last column says.

| Property | In one sentence | Harm when it breaks |
|---|---|---|
| `AtMostOnce` | No `write` or `irreversible` side effect happens twice for one idempotency key. | A customer gets two emails, or is charged twice. |
| `RetryableMeansNothingSent` | When the brain is told `retryable`, no request with that key reached the service. | The brain retries as a new effect with a new key, which no service can dedupe, so the effect happens twice. |
| `BrainSeesLedger` | An `ok`, `invalid_args` or `permanent` result the brain folds is the result the ledger keeps. | The brain acts on an outcome that differs from the record that every later replay returns. |
| `DoneIsFinal` | A `done` ledger row is never overwritten or cleared. | A replay sends again, or returns a different result. |
| `SingleLiveExecution` | At most one execution of the step runs at a time, even when a replay is tried while a worker presumed dead still runs. | The two findings below: the brain is told `retryable` after a send, or a result the ledger doesn't keep. |
| `StaleFenceNeverWrites` | No write by an execution whose token is stale (another execution has taken the thread since) ever lands, in the ledger or as the saved step result. | A holder that lost its lock overwrites what the thread's current execution decided. |
| `LeaseIsCurrent` | A held lease always carries the thread's current token: once taken over, a worker never holds the run again (S7, ADR 0106). | Two workers each believe they hold the run, and the stale one keeps renewing it. |
| `LeaseVersionMatches` | A worker on a different code version never claims the run, even after its lease expires (S7). | A deployment changes code mid-run instead of resuming or recovering with the code that started it. |

These come from prd.md invariant 6, C1, C6 and K5, from ADR 0009, from ADR 0012 (the thread lock), from ADR 0050 and ADR 0060 (the token) and from ADR 0106 (leases).

The outbox promises are definitions in `models/Outbox.tla`:

| Property | In one sentence | Harm when it breaks |
|---|---|---|
| `StoredOnce` | Each event is one row, whatever re-ran. | The stream holds the same tool result or run start twice. |
| `DeliveredOnce` | A UI tailing with `read(cursor)` receives each event at most once. | The UI shows a message, call or result twice. |
| `NoneMissed` | The UI never skips an event below the furthest one it has received. | An event never reaches the UI, e.g. a tool result or an approval request. |
| `EveryEventArrives` | Once every run has finished and the UI has caught up, it has every step's event of every run on the thread. | A second run's events dedupe against the first's (U34). |
| `InsideStartedSegment` | A step's event comes after the `RUN_STARTED` of the segment that wrote it. | The UI receives events for an AG-UI run that never started. |
| `KilledStaysOpen` | A segment a kill ended never gets a `RUN_FINISHED`. | The UI shows a killed segment as finished (X3, X6 expect it open). |
| `FirstWins` | A committed event is never changed or removed. | The UI's copy differs from the outbox, or it receives the event again. |

These come from prd.md C5 and invariant 14, and from ADR 0014.

The cost cap promises are definitions in `models/CostCap.tla`:

| Property | In one sentence | Harm when it breaks |
|---|---|---|
| `NoCallOverBudget` | A model call starts only while its agent's saved spend is under its budget: the cap for the root, its share for a child. | A run keeps paying for model calls after its cap is spent. |
| `SharesWithinRemaining` | A batch's cost shares never sum above what the parent had left when the batch started. | Concurrent children together spend more than the run had left. |
| `OneCallInFlight` | A capped agent has at most one model call in flight. | The bound below no longer holds: each call of a batch can overshoot (#84). |
| `Bounded` | The run's saved spend stays within the cap plus one model call per running agent. | The cap stops nothing: a tree of agents overspends without limit. |
| `BilledWithinBound` | What the provider bills stays within the same bound, across any number of kills: a call a kill lost is charged before its step calls again, at its request's ceiling when the port gives one. | A kill during model calls is paid for twice, once per kill. |
| `KeptAnswerFolded` | An answer a model step kept before writing events about it is the one its agent folds: a kill after it never turns the step into a stop. | The stream shows a paid answer the run then drops (#129). |
| `StopsOnlyWhenBoundSpent` | Lost calls stop an agent only when their charge spends what its call may draw on. | A kill during a capped run's first model call stops a run that had budget for it (#126). |
| `KeptAnswerCalledOnce` | A model step that kept an answer folds it without calling the model again. | Every kill after an answer was kept pays for a second call whose answer is thrown away (#171). |

These come from prd.md K11 and K4, and from ADR 0027, ADR 0040, ADR 0062, ADR 0078 and ADR 0103.

## Does your change touch the verified code?

The model describes the functions below. If your diff changes any of them, or changes how a runtime saves or replays a step, rerun the check and read the "Keep it in step" section. `just formal stale` lists the covered files whose content no longer matches the sha256s recorded for them in `models/coverage/`, with the parts that moved. `just formal` and `just check` (so CI) fail while any covered file is stale.

`models/coverage/<file>.toml` holds one sha256 per part of a covered file: each top-level statement, class header, statement in a class body (`Class.method`) and line of names in a long import, with the comments above it. Every line of the file is in exactly one part, so any edit leaves a part stale; only moving a whole part unchanged does not. Two branches that change different parts merge without a conflict, on GitHub's "Update branch" too (ADR 0123). To cover a new file, run `just formal sync <file>`; to stop covering one, delete its `.toml`.

| Code | What it does | Model action in `Ledger.tla` |
|---|---|---|
| `kernel/steps.py` `ToolStep.run` | builds the context and key, and turns a `ToolFailure` into the step's `EffectResult`. Its observer callbacks, its observers' effect scope (entered around the tool call, guarded, never swallowing its exception) and its `TOOL_CALL_RESULT` write touch no ledger state; a sink write that raises ends the step like a crash | `Get` to `Save` as a whole |
| `contract/ledger.py` `_LedgeredTools._claim` | `store.get`, then `store.start` if there is no row, looping on `KeyError` | `Get`, `Start` |
| `contract/ledger.py` `_LedgeredTools.run` | returns a stored `done` result, returns `unknown_outcome` for a started non-idempotent call, and records the outcome | `Get` (the checks), `Send` (the `except`/`else` branches) |
| `kernel/steps.py` `_Boundary.run`, `_Boundary._once` | timeouts, classification, the only retry loop | `Outcomes`, `Send` |
| `contract/sqlite.py` `SQLiteLedgerStore.get/start/finish/clear` | one statement each, in a fenced transaction (below). `finish` and `clear` touch only `started` rows | `Get`, `Start`, `Finish`, `Clear` |
| `ports/postgres.py` `PostgresLedgerStore.get/start/finish/clear` | the same, one statement each in a fenced transaction. `start` is `INSERT ... ON CONFLICT DO NOTHING` and raises `KeyError` when it inserted nothing. A `finish` or `clear` that waited on another's row lock re-checks `status='started'` on the committed row (READ COMMITTED) | `Get`, `Start`, `Finish`, `Clear` |
| `contract/sqlite.py` `fenced_transaction`, `ports/postgres.py` `fenced_transaction`, `contract/fence.py` `fenced` | every store write, and the ledger's `get`, is one transaction that first reads the thread's token (`BEGIN IMMEDIATE` on SQLite; `SELECT ... FOR SHARE` on Postgres, which an acquire's bump waits for) and raises `StaleFence` unless it is the fence's. `LangGraphHost._execution` puts its fence in force for the whole execution | `Current` (in `Get`, `Start`, `Finish`, `Clear`, `Save`), `Refuse` |
| `kernel/ids.py` `idempotency_key` | the same scope gives the same key on every replay | one key per model |
| `runtimes/plain.py` `_PlainRuntime.tool` | calls `ToolStep.run` for each tool effect | `StepStarts` |
| `runtimes/langgraph.py` `LangGraphHost._execution` (from `start/resume`), `contract/sqlite.py` `SQLiteThreadLock.acquire` | take the thread's non-blocking `flock` before reading the thread's state, then bump the thread's token row; a caller that can't gets `ThreadBusy` and runs nothing | `StepStarts` (the `Fence` guard, `token`, `held`) |
| `contract/sqlite.py` `SQLiteThreadLock.release` (`os.close`), process death | the lock drops only when `start`/`resume` returns or the process is gone; no timeout or lease releases it | `Release` |
| `ports/postgres.py` `PostgresThreadLock.acquire/release` | the same guard and token on Postgres with a session advisory lock (`pg_try_advisory_lock`), but the server also drops it when its connection drops while the holder runs. On a shared pool (#110) the lock's connection goes back at `release` unlocked, or closed if the unlock failed, so no later borrower holds it | `StepStarts`; `Release` with `LockLoss` (`ledger-lock-lost`) |
| `runtimes/langgraph.py` `_Runtime.tool`, `LangGraphHost.step` | one `@task` per tool effect; its result is saved before the caller sees it | `StepStarts`, `Save` |
| `ports/postgres.py` `PostgresLeaseStore.claim`, `runtimes/langgraph.py` `LangGraphHost._execution` under `leased` | a worker claims a queued run or an expired lease with `FOR UPDATE SKIP LOCKED` and bumps the thread's token in the claim's transaction; the host runs the leased execution under that token, taking no lock (S7, ADR 0106) | `StepStarts` (with `Leases`) |
| `server/worker.py` `Worker._renew`, a killed or frozen worker | a lease ends when its holder stops renewing while it still runs | `Expire` (`ledger-lease`) |
| `ports/postgres.py` `PostgresLeaseStore.renew/release` | renew and release match the lease's token, and renew the thread's current token too; a stale holder's renew raises `StaleFence`, its release changes nothing | `Renew`, `LeaseIsCurrent` |
| `runtimes/langgraph.py` `_SQLiteSaver.cursor`, `_PostgresSaver._cursor` | each checkpoint save (`put`, `put_writes`) is one fenced transaction, like a store write | `Save` (`Current`), `Refuse` |

One model action is one atomic thing in the code: one store transaction, one tool call, or the runtime saving the step result. Python between two of them touches no shared state, so the model folds it into the action before it.

| Code | What it does | Model action in `Outbox.tla` |
|---|---|---|
| `contract/sqlite.py` `SQLiteOutboxStore.append` | `BEGIN IMMEDIATE`, `SELECT` the key, `INSERT` only a new key above the live numbers, the SQLite outbox floor and the retention stubs, `COMMIT`; a kill rolls back the row and its number | `Alloc`, `Commit`, `Crash` |
| `contract/sqlite.py` `SQLiteOutboxStore.read` | one `SELECT` of rows numbered above `after`, in order; events come back without their numbers, so a reader's cursor is a count | `Read` |
| `ports/postgres.py` `PostgresOutboxStore.append` | one transaction: `LOCK TABLE outbox IN EXCLUSIVE MODE` (other appends wait, reads don't), `SELECT` the key, `INSERT` only a new key as `MAX(seq) + 1` (above the retention stubs' `last_seq` once retention deleted events), `COMMIT`. No sequence, so a duplicate takes no number and numbers commit in order | `Alloc`, `Commit`, `Crash` |
| `ports/postgres.py` `PostgresOutboxStore.read` | as `SQLiteOutboxStore.read`; each statement sees only committed rows (READ COMMITTED) | `Read` |
| `contract/sqlite.py` `SQLiteOutboxStore.thread`, `ports/postgres.py` `PostgresOutboxStore.thread` | one `SELECT` of one thread's rows numbered above `after`, in order, with their numbers (the run API's reader, ADR 0100); its cursor is the last number it got. On the model's one thread with dense numbers that is the count `Read` keeps | `Read` |
| `contract/outbox.py` `outbox_key`, `contract/events.py` `event_key` | the stored key: thread, run id, subject path, kind, and the segment for per-segment kinds only | `Key` |
| `runtimes/langgraph.py` `LangGraphHost._start/_resume`, `contract/sqlite.py` `SQLiteSegmentStore`, `ports/postgres.py` `PostgresSegmentStore` | each call takes its segment (one upsert) before anything runs; one call per thread at a time (the thread's lock) | `Begin` |
| `runtimes/langgraph.py` the entrypoint, `runtimes/plain.py` `PlainHost.start` | `RUN_STARTED` before any step, `RUN_FINISHED` with the result or the pause | `Begin`, `End`, `Return` |
| `kernel/steps.py` `ToolStep`, `contract/model_step.py` `ModelStep`, `contract/agent.py` `AgentStep.run` | write their events inside the step, before the runtime saves it; a saved step never runs again | `StepRuns`, `Save` |

| Code | What it does | Model action in `CostCap.tla` |
|---|---|---|
| `kernel/agent.py` `run_agent` | before a batch that calls a model, fails a capped agent whose batch holds more than one model call (ADR 0045), and stops the agent with `cost budget spent` once `left(cap, spent) <= 0`; a batch without a model call runs | `Call`, `Delegate` (the `Batch` and `n > 0` guards) |
| `kernel/agent.py` `run_agent`, `kernel/gate.py` `_Gate._metered`, `_Gate._charged`, `_Gate.spent` | sums the usage of the results the runtime returned (saved ones on a resume), each model step's lost-call charge included (`ModelResult.total_usage`), in listed order, after the batch joins | `Counted`, `SpendOf`, `Join` |
| `kernel/gate.py` `_Gate.plan`, `_Gate.llm` | hands a capped call to the host as a `MeteredCall`: `left` is what the agent has left less the batch's cost shares, `basis` the most one of its saved calls cost | `Left`, `Basis` |
| `kernel/gate.py` `_Gate._metered` (`largest`), `_Gate.agent`, `kernel/subagents.py` `Delegation.basis`, `run_agent(basis=)` | the basis grows with each saved call's own usage, never a charge; a child starts from its parent's | `Basis`, `Return` (`big`), `Delegate` (`inh`) |
| `contract/charges.py` `ModelSettlement._call`, `contract/sqlite.py` `SQLiteCallMarks.mark`, `ports/postgres.py` `PostgresCallMarks.mark` | marks a capped call before it starts (one autocommit upsert per mark); with earlier marks it charges each at its request's ceiling, else at the basis (`contract/charges.py` `lost_charge`), or everything left with neither, and raises `ChargedFailure` (spent) without calling when that spends `left`; otherwise it calls and returns a `ChargedResult` | `Mark`, `Each` |
| `contract/charges.py` `ModelSettlement.answer`, `runtimes/langgraph.py` `_kept` | a marked run charges lost calls and keeps its first outcome with that charge in a nested task saved before any events, including on sinkless hosts; a step re-run after keeping an answer gets it back and neither charges, stops nor calls (ADR 0103) | `Answer` (`kept`, `klost`), `Refold`, `Mark` (its `kept` guard) |
| `ports/model.py` `PydanticAIModel.ceiling` (`contract/charges.py` `CallCeiling`) | bounds a request's cost from its size and the effective `max_tokens` sent to each candidate at its model's prices; at least what the provider bills for it | `Ceil`, `Costs`, `LostCost` |
| `kernel/agent.py` `run_agent` | a `ChargedFailure` that spent the budget ends the agent `stopped` with `cost budget spent`, its charge counted | `Mark` (the `stop` flag) |
| `runtimes/langgraph.py` `_Runtime.llm`, `_model_result`, `runtimes/wiring.py` `AgentRuntime` | the host wires fenced marks into `ModelSettlement`, and saves a step's charge with its answer or failure, so a replay of the saved step counts it | `Mark`, `Return` |
| `kernel/gate.py` `_Gate.plan`, `kernel/subagents.py` `left`, `cost_shares` | splits what the parent has left into equal shares for the batch's delegations, each rounded down; the rest stays with the parent | `Delegate`, `Split` |
| `kernel/subagents.py` `spend`, `kernel/steps.py` `dispatch_child`, `contract/agent.py` `AgentStep.start/run` | a child runs with its share as its cap and reports its subtree's usage in its saved result | `Return`, `End`, `Join` |
| `runtimes/langgraph.py` `_Runtime.llm`, `LangGraphHost.step` | one `@task` per model call; its result is saved before the caller sees it | `Return` |
| `runtimes/langgraph.py` the entrypoint | reads the run's cap back from the saved input on every resume | `Cap` is a constant |

| Code | What it does | Model action in `SpendLimits.tla` |
|---|---|---|
| `contract/spend.py` `SpendStep._call` and `features/spend.py` `SpendLimits.check` | settle in-flight charges before a new check, give the hard threshold priority, and journal the admitted period before calling the model | `Start`, `Ask`, `Charge`, `Roll` |
| `contract/spend.py` `SpendStep._charge`, `SpendStep._allow` and `features/spend.py` `SpendLimits.charge`, `SpendLimits.allow` | reuse the recorded UTC period and apply each call or allowance token through the fenced batch store | `Charge`, `Apply`, `Resume` |

## Run the check

GitHub Actions runs the full suite on every pull request, merge group, and push to main.
On the shared worker machine, run only the individual model check for an action you changed.

```sh
just formal
```

On the first run, the script downloads a pinned Eclipse Temurin 21 JRE and `tla2tools.jar` v1.8.0. It checks both against sha256 sums in `scripts/formal.py` and keeps them in `~/.cache/agent-harness/formal` (set `FORMAL_HOME` to move them). The first run needs the network. Every later run works offline and takes about 15 seconds. Java does not need to be installed. Supported platforms are Linux and macOS on x64 and arm64.

TLC uses a 2 GiB maximum Java heap by default. Set `FORMAL_TLC_HEAP` to a JVM heap size such as `512m` to override it.

Other commands:

```sh
just formal install                  # download the tools; prints the java and jar paths
just formal tlc ledger               # TLC's full output for one check, with the trace
just formal tlc ledger AtMostOnce    # one property only
just formal export ledger-overlap DIR  # the spec, a .cfg and the chart view, for /statechart
just formal stale                    # covered files whose parts differ from models/coverage/
just formal sync                     # record the covered files' current hashes
just formal sync contract/new.py     # the same, and start covering contract/new.py
uv run python .claude/skills/formal-verify/scripts/replay_findings.py  # replay the findings on the real code
```

`just formal` runs every check and every broken variant in the model manifests. Each spec has one manifest beside its `.tla` file, named `models/<Spec>.toml`. CostCap uses `models/checks.toml`, the path that crash test X10 reads. In each manifest, `[temporal]` lists properties that go under `PROPERTY` in the TLC config. All other properties go under `INVARIANT`.

The command exits 0 only when every result matches the manifests:

- Each `ok` line under a check name is a set of properties that hold, or a known finding that still breaks.
- Each `ok mutant` line is a broken variant of the code that the check caught.
- A `FAIL` line is a result that differs from the manifest. Read it as the start of the next section.
- A `WARNING covered code changed` line means the pass does not yet speak for that diff.

Each counterexample is printed as its actions, such as `Send(1)[reached, ok]`. The `(1)` is the execution of the step. The bracket says whether the request reached the service and what the boundary returned.

## Read every result with /statechart

Read each result with the `/statechart` skill. For a broken property, it shows the shortest path in plain words. For a passing check, it draws how the call moves between states. Give it the files from `just formal export <check> <scratch dir>`, with `Ledger.view.mjs` as the view. Keep the scratch dir outside the repo. `/statechart` installs its own TLC. If its install fails, its error message says how to point it at a TLC, and `just formal install` prints the paths of the one this skill uses. The `ledger` check has more states than a full chart can show. Lower `MaxAttempts` and `Executions` in the exported `.cfg` to see the whole graph.

## Real bug or modeling error?

A new `FAIL` that says a property breaks is a bug in the code until you show the model is wrong:

1. Write the path in code terms: which execution called which store method or tool, and what each one returned.
2. Replay it on the real code, one step for each action. Copy a scenario in `scripts/replay_findings.py`. Two `ToolStep.run` calls with one scope and a real `SQLiteLedgerStore` stand for two executions of one step. Fake tools wait on events so that the store calls happen in the model's order.
3. If the replay breaks the promise, it is a finding. Report it with the path. Do not weaken the property or the model until it passes.
4. If the replay cannot follow the path, find the action that does something the code cannot do. Fix that action, and give the reason in a comment that cites the code.

A `FAIL` on a mutant that is no longer caught means the model stopped checking that code. Treat it the same way. Find which action lost the behaviour.

## Keep it in step

When you change covered code on purpose:

1. Change the matching action in `Ledger.tla` so it does what the new code does. Keep one action per atomic step, and cite the code in a comment.
2. If you removed a guard that a mutant breaks, the mutant's `edits` may no longer match. Rewrite the mutant in that model's manifest to break the new code's guard.
3. Add a mutant for any new guard. A guard that no mutant breaks is a guard the check has never been seen to need.
4. Run `just formal` and the replay script.
5. Run `just formal sync` only after you have confirmed that every model action still matches its code. Commit the new hashes in the same commit as the code change, so the PR needs no follow-up. A rebase conflict in `models/coverage/` means both branches changed the same part: resolve the code, confirm the models against it, and run `just formal sync` again.

## What a pass covers

These bounds and assumptions hold for every check:

- **One key.** It is one tool call in one run scope. Keys of different effects never share a row, because `idempotency_key` hashes the whole scope.
- **Bounds.** The `ledger` check uses up to 3 executions of the step (2 crash replays) and `max_attempts` 1 to 3. The `ledger-overlap` and `ledger-lock-lost` checks use 3 executions and `max_attempts` 1 to 2. `ledger-unfenced` uses 2 executions and `max_attempts` 1 to 2. Each tool call may return any of these outcomes: a value, a non-JSON value, a timeout, another exception, or a `ToolFailure` of any kind, with or without `nothing_sent`.
- **Trusted.** A port that sets `nothing_sent` sent nothing (K5). An idempotent service dedupes by key and answers every success with one value (C1). Each SQLite statement is atomic.
- **Contained is a write.** The ledger takes a `contained` call down its `write` path (ADR 0096), so the model's write tool covers it. The sandbox's two stages (`features/sandbox.py`) touch no ledger state: the reattach stage before `Get` and the sandbox log's append after `Send` are fenced writes to their own tables, and a `StaleFence` from either ends the step like a crash there. `run_command` sets `nothing_sent` only when it never reached a sandbox. The workspace (ADR 0104) is the same: its copy stage sits before `Get` with the reattach stage, its file tools and `apply_changes` run inside `Send`, and the patch an approval shows is read in the host's ask step, which no model covers and which touches no ledger, outbox or call-mark state.
- **The durable runtime.** It reruns a step after a crash with the same scope, and it keeps the first saved result of a step. LangGraphHost does both: one `@task` per step, saved before the caller sees the result (ADR 0012). It holds the thread's lock for the whole of `start`/`resume`, and every write it makes checks the lock's token. The model's `Fence` is that lock, at the granularity of the one step it models, and `Tokens` is that check. A store call that raises, such as `connect` giving up after 30 s, ends the step like a crash at that point.
- **The lock.** `flock` is released by the OS when the process exits, and SQLite needs a local disk, so every process that can open the database sees the same lock. A lock that can be lost while its holder runs, such as a Postgres session the server drops (M1) or an expiring lease (M2), is `LockLoss`. Without the token that is the `lock-released-while-running` mutant; with it, `ledger-lock-lost` holds every promise but `SingleLiveExecution`, which it doesn't claim: the stale holder runs on, but every write it tries, and its ledger read, raises `StaleFence`. Its tool call is outside the database, so the token can't stop it; the fenced ledger read keeps it from sending on the new holder's claim.
- **Trusted for the token.** A write's token check and the write are one transaction, and no acquire commits between them: SQLite has one writer at a time, and on Postgres the check's `FOR SHARE` makes the acquire's bump wait for the write to commit. `tests/unit/test_fence.py` shows it on both backends (`test_a_write_that_checked_its_fence_commits_before_the_next_acquire`).
- **Retention is outside.** The retention job (ADR 0121) rewrites a `done` row's result to a spent `unknown_outcome` (still `done`, so a retry still never sends) and deletes a run's outbox events, only for runs that ended more than their tenant's window ago, while it holds the thread's fence. No execution of the thread runs then, so no modeled action interleaves with it; `DoneIsFinal` and the outbox's `FirstWins` are promises inside the window.
- **Not modeled.** These are not modeled: `read` tools (they pass through the ledger), approvals, the batch runner, sub-agents, events (the outbox model covers them), the attempt counter (it changes no ledger decision), and extensions at `Stage.TOOL` (invariant 13 forbids retries there). Reconciliation after `unknown_outcome` is also out. So is liveness: a non-idempotent call whose claim crashed stays `unknown_outcome` forever, which is safe and by design.

For the cost cap model:

- **Bounds.** The `cost-cap` check uses a cap of 5 units, calls of 1 or 2 units, a root with up to 3 calls, one batch of 2 concurrent children with up to 3 calls each, the root's own calls in that batch or not, brains that put up to 2 model calls in one batch, and up to 3 kills, so a step can lose up to 3 calls. Its model port gives no ceiling (`Ceil = 0`), so lost calls are charged at the basis. `cost-cap-ceiling` is the same with calls of 1 to 3 units and a port that bounds every request at 3 (`Ceil = 3`): at 2, a lost call charged at the basis instead of the ceiling stays within the bound's slack.
- **Abstracted.** Dollars are whole units; `cost_shares` rounds down in `Decimal` the same way the model's `\div` does. One level of children: a child's share is its cap, so a grandchild repeats the same split one level down. A kill keeps phases, shares, bases and stops because the resumed loop re-derives them from the same saved results; the marks are durable rows. A batch a kill cut short is decided and checked again from saved spend. `Mark` folds a mark's upsert, the check on its count and the request leaving into one action: a kill between them bills a call the provider never got, which only makes `billed` larger. One `marks` counter per agent stands for its current step's row; the next step has its own path, so `Return`, `Refold` and the stop clear it. One `kept` slot per agent, with the charge saved beside it (`klost`), stands for its current step's nested outcome task; `ans` says its call answered in this process, so a step calls again only after a kill. A re-run that finds a kept answer folds it in `Refold` without a `Mark`: the code still saves a mark first, but the step is done with its marks once it saves, so that mark charges nothing. A resumed run decides from saved results, so an agent whose step a kill cut short (marked, or with a kept answer) runs that step again rather than ending or delegating, unless it is stopped or its saved spend stops it; a root's cut-short call in a batch of delegations runs again inside the batch. The ceiling is a constant of the port rather than of each request: `Costs` keeps every call within it, which is all the code relies on.
- **Trusted.** A model port reports every call's usage, and a capped agent fails on a call with no price before it calls again (ADR 0040), so spend is always a number. The batch joins before the parent decides again (invariant 4). With a ceiling (`cost-cap-ceiling`), a call costs at most its request's ceiling, lost or not: that is `CallCeiling`'s contract, and `PydanticAIModel` meets it as long as the provider holds output to `max_tokens` and gives no more tokens than bytes plus its framing (ADR 0078). Without one (`cost-cap`), a call a kill lost cost at most its agent's basis, the most one of the saved calls it knows of cost (`LostCost`); this is the estimate of ADR 0062, an assumption, not a bound the code can prove. Where it fails, each lost call can overshoot by what it cost above the basis. With neither, the model lets a lost call cost up to `MaxCost`, and the code charges everything left.

For the outbox model:

- **Bounds.** The `outbox` check uses 2 runs on one thread, 2 steps per run that write concurrently, and 2 calls per run, so segments come from a pause, a kill, or both. A kill can happen between any two actions, including inside an `append`.
- **Abstracted.** One event per step stands for all its events: a step's events share the step's subject path, so they dedupe and roll back the same way. `SUBAGENT_STARTED` and the suspended `SUBAGENT_FINISHED` carry the segment like `RUN_STARTED`. The model step's nested outcome save (ADR 0014) is not modeled: it changes what an event says, not whether it is stored once.
- **Trusted.** SQLite has one writer at a time and readers see only committed rows (WAL). On Postgres the outbox's table lock gives the same one writer, and READ COMMITTED shows readers only committed rows. `append-without-write-lock` is what breaks when that stops holding, as with a Postgres sequence and concurrent writers.

## Findings

Two promises break when two executions of one step run at the same time. That happens when a worker that was presumed dead keeps running while a replay starts. PlainHost runs each step once. LangGraphHost prevents it with the thread lock, so the `ledger-overlap` check, where a replay is tried while an earlier execution still runs, now holds every property. `just formal` keeps both findings visible as expected breaks of the `ledger-unfenced` check, the same model without the lock. `replay_findings.py` reproduces both on the bare `ToolStep` in the working tree. The server workers (M2) must keep the same promise.

1. **`RetryableMeansNothingSent` breaks.** Take an idempotent tool. Execution 1's `_claim` starts the row. Its tool call fails with `retryable` and `nothing_sent=True`. Execution 2's `get` then reads `started`, and the tool is idempotent, so execution 2 calls the tool too. Execution 1 has `entry is None`, so it calls `clear` and returns `retryable`, and the runtime saves that result. Execution 2's request then reaches the service. The brain is told nothing happened, but the service received one request, and the ledger has no row. A non-idempotent tool breaks in the same way: execution 2 reads the ledger after the `clear`, claims the key and sends.
2. **`BrainSeesLedger` breaks.** Take an idempotent tool. Execution 1 claims the key and sends, and the service says ok. Execution 2 reads `started` and sends too. Execution 1's `finish` stores `done ok`, and then execution 1 dies before the runtime saves its result. Execution 2's call fails with `permanent`, for example a 409 for a duplicate that is in flight. Its `finish` changes nothing because the row is `done`. Execution 2 returns `permanent`, and the runtime saves that. The brain is told the call failed, while the ledger, and every later replay, says it succeeded.

`AtMostOnce` and `DoneIsFinal` still hold in that scenario.

A lock lost while its holder runs (Postgres) brings both findings back without the token (`lock-released-while-running`). With every write checking the token, `ledger-lock-lost` first found a third way: the stale holder's ledger `get` read the new holder's claim, so an idempotent tool sent again, and the new holder's `retryable` (nothing sent by it) cleared its claim and told the brain nothing went out. The ledger's `get` is fenced like a write since (ADR 0060), and the `ledger-read-unfenced` mutant keeps that visible.

3. **`BilledWithinBound` broke (cost cap), closed by ADR 0062 (#83).** The cap counted the spend of saved results only. A kill while model calls were in flight lost their usage: the provider charged them, but no result was saved, and the resumed run called again, so each kill could add one unrecorded call per running agent. TLC's shortest path, before the fix: the root calls (1 unit) and delegates with its own call in the batch; both children call; a kill bills the 3 calls in flight (2 units each); both children call again; a second kill bills 11 units against a bound of 10. Now each capped call is marked durably before it starts (`SQLiteCallMarks`, `PostgresCallMarks`), and a step that runs again charges its earlier marks at the agent's basis before it calls: when that spends what the call may draw on, it stops the agent instead. `cost-cap` holds `BilledWithinBound` under the trusted assumption above; the `calls-not-marked`, `lost-calls-charged-after-the-call`, `no-basis-charges-nothing` and `batch-call-draws-on-shares` mutants break it. `tests/unit/test_cost_cap.py` and crash scenario X10 show it on LangGraphHost, on SQLite and Postgres.
4. **Lost-call edges, closed by ADR 0078 (#125, #126, #129).** Extending the model with each request's ceiling and a step's kept answer, the code before ADR 0078 broke three promises. On `cost-cap-ceiling`, `BilledWithinBound`: a lost call charged at the basis can have cost up to its ceiling: the root saves a 1-unit call, so the basis is 1, then two kills each lose the calls in flight of the root and both children, billed at 3, and the bill passes the bound. `StopsOnlyWhenBoundSpent`: a kill during the root's first call (no basis) charged everything left and stopped a run that had budget for its ceiling (`Call → Mark → Crash → Call → Mark`). On `cost-cap`, `KeptAnswerFolded`: a step that kept its answer, killed before its save, counted that call as lost when it ran again and stopped without folding it (`Call → Mark → Answer → Crash → Call → Mark`). Now a lost call is charged at its request's ceiling when the port gives one, and a step about to stop reads its kept answer first and folds it. The `lost-calls-charged-at-the-basis`, `no-basis-fails-closed-despite-a-ceiling` and `kept-answer-charged-as-lost` mutants keep each visible; `tests/unit/test_lost_call_edges.py` shows them on LangGraphHost.
5. **`KeptAnswerCalledOnce`, closed by ADR 0103 (#171).** Before it, a step killed after keeping its answer called the model again on resume when it had budget left, threw that answer away for the kept one and charged the kept call as lost: two paid calls for one answer (`Call → Mark → Answer → Crash → Call → Mark`). Now the charge and the call run inside the kept outcome, so the kept answer comes back with its charge and nothing else runs. The `kept-answer-called-again` mutant keeps it visible; `tests/unit/test_lost_call_edges.py` and X6 show it on LangGraphHost.

## Broken variants it catches

Each model's manifest lists the code change and property that must break for each mutant. A mutant's `edits` are exact old/new string replacements in that model's `.tla` file. The mutants cover these changes: clearing a key that a replay did not claim, clearing after a send, rerunning a started non-idempotent call, clearing instead of storing `invalid_args` or `permanent`, sending before claiming, retrying a write that may have sent, `start` without `KeyError`, `finish` overwriting a `done` row, a thread lock released while its holder still runs with no token, a write that skips the token, a ledger read that skips it, an acquire that doesn't bump it, and a resume that doesn't take the lock. For the outbox: an append that takes its number outside one write transaction, a duplicate that consumes a number, a duplicate that replaces the stored event, a once-per-run event keyed by segment, a per-segment event keyed without it, a key without the run id, and a segment counter advanced when a call returns instead of when it begins. For the cost cap: a check after the model call instead of before, a model call batched with delegations that skips the check, a capped batch whose several model calls start after one check, every concurrent child given all that is left, shares of the whole cap instead of what is left, spend counted in memory instead of from the saved results, a capped call with no mark before it, lost calls charged only after the step calls again, a lost call with no basis charged nothing, a batch's own call that draws on its children's shares, a lost call charged at the basis though its request has a ceiling, a first call's loss that fails closed despite a ceiling, a step that charges before reading the answer it kept, and a step that calls again after keeping its answer.

## Next properties

Add each one as its own module next to `Ledger.tla`, with `[[check]]` and `[[mutant]]` entries in its manifest and its files covered with `just formal sync <file>`. Model each one only after its code has merged:

- **Approvals (#5).** An approval authorises only its exact call, once. It is bound to the arguments' hash and the run scope, and it is recorded before the resume (invariant 7). The approval stage runs before the ledger in the same step, so the first step of the model is to add an approval check in front of `Get`.
- **Parallel sub-agents (#6).** Parallel sub-agent results never swap after a kill. A batch joins results by effect id in listed order (invariant 4), and each sub-agent has its own durable namespace (invariant 5). Model the siblings, a kill at any point, and the resume.
- **Leased workers, M2.** The token is modeled (`Tokens`, `LockLoss`, `ledger-lock-lost`). A heartbeat lease (S7) reuses it (#53): check that the lease's renewal and expiry keep `ledger-lock-lost` holding, and model approval `put` if a lease ever spans an approval.
- **Cost cap: nested children and per-tenant budgets.** `CostCap.tla` has one level of children. Add a grandchild batch if the split ever differs by depth, and model F8's per-user and per-tenant budgets (M1b) as a second cap checked at the same point.
