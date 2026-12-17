# 0099 · Concrete M2b test boundaries

Status: proposed for Mi's review in the M2b T0 PR (#180), 2026-12-17

`prd.md` section 7 "Public interface (M2)" fixes the M2b module paths, the lease protocol, `Host.fork`, `retain` and the new `just` commands, but leaves open how a run reaches a worker, what the inspector's JSON holds, where the operator commands find their database and how tests control time. As ADR 0077 did for the building blocks, T0 records its choices here so the M2b tickets share one definition of done. Every new operation is a `NotImplementedError` stub naming its ticket, and every M2b test is `xfail(strict=True, raises=NotImplementedError, reason="#<ticket>")`. The M2b stubs sit on M2a's (#174): its `create_app`, `Caller`, audit log and `tests/server.py` kit.

## Workers and leases (#53, #56)

- `contract/leases.py` defines `type Clock = Callable[[], float]` (seconds, as `time.time`). `PostgresLeaseStore(url, *, pool=None, clock=time.time)` reads lease expiry from it; `agents.cli.retention(argv, *, clock=time.time)` reads "now" from it. Reason: `fake_clock` makes a lease expire or a window pass without waiting.
- `server/worker.py` adds `submit(host, leases, thread_id, agent, task, *, code_version, max_cost_usd=None, timeout_s=None, context=None) -> run_id`, `answer(host, leases, thread_id, answers)` and `NoWorker`. `submit` queues a start stamped with a code version and returns the run id the run will have; `answer` saves answers to a paused run and queues it again for its version, or raises `NoWorker`, whose message names `just fork`, when no worker of that version is left. The routes call them once workers run the runs. Reason: the lease protocol has no place for a run's agent and task, and the start route returns a run id before any worker has claimed the run.
- `Worker` takes no name: it claims under one it makes. Tests tell workers apart by the pool's process names, not by `Lease.worker`. Reason: section 7's constructor has none.
- A run's code version is the one that queued it: `submit(code_version=)` for the routes, `HARNESS_CODE_VERSION` for `just fork`. The version stamp (K9) is unchanged. Reason: S7 tags workers and runs, not stamps; adding a field to `VersionStamp` would be a spec change.

## Inspector and fork (#51)

- Step k is the root agent's k-th turn, counted from 1: one model call and the batch it asked for. `from_step=k` reuses turns 1 to k, their sub-agents included; a turn whose batch was paused resumes that batch in the fork, asking its open questions again in the fork's run scope. "The last step" of a paused run is the turn it paused in. Reason: "the first k steps" and "turns up to from_step" then agree.
- The inspector's JSON is `{thread_id, runs: [...]}`, each run with `run_id`, `agent`, `status`, `context`, `trace_id`, `forked_from` (`{thread_id, run_id, from_step}` or null), `stamps` (`[{path, stamp}]`), `steps` (`[{path, status, attempts}]`), `tool_calls` (`[{path, tool, args_hash, ledger}]`, `ledger` null for a read), `costs` (`{usage, lost_calls}`, each a `Usage`), `approvals` (`[{id, tool, args_hash, approved, approver, requested_at, decided_at}]`), `questions` and `unknown_outcomes` (`[{path, tool}]`). `GET /threads/{id}/inspect` returns the same JSON. The fork's source is checked through `forked_from`. Reason: U69 and U70 need fixed keys; the audit trail's own line is the route's.
- `just inspect`, `just fork` and `just retention` are `agents.cli.inspect(argv)`, `fork(argv, *, model=None)` and `retention(argv, *, clock=time.time)`, beside `main` and M2a's `resume`, each recipe calling its function. `just fork` takes `just run`'s `--tools`, `--runtime` and `--model` and builds the agents in `./agents`. Reason: M2a's pattern for `just resume`, so an agent named `inspect` still runs with `just run`.

## Operator commands and retention (#128)

- `just inspect`, `just fork` and `just retention` read the stores at `HARNESS_DATABASE` (a `postgresql://` URL or a SQLite file), or `./.harness/harness.sqlite` when it is unset. Reason: an operator inspects the production database, which `just run`'s default never names.
- Retention windows come from `HARNESS_RETENTION_DAYS`, a JSON object of tenant id to days; any other tenant gets `retain`'s 30. `just retention --dry-run` deletes nothing. Reason: the job and its route need the same windows, with no new config file.
- `RetentionStore` (`put`, `get(thread_id, run_id)`) with `SQLiteRetentionStore`, `PostgresRetentionStore` and `Backend(database).retention` keeps the stubs. Reason: U71 must read a stub back, and `retain` takes its stores as an object.
- U71 checks "contents deleted" as "no row of any table holds the run's sentinel", call marks as "no `model_call_marks` row names the run", and the audit lines as unchanged. Reason: the test can't name every implementation table, and a sentinel finds content wherever it is kept.

## Triggers (#181)

- `verify_webhook(secret, headers, body) -> JsonValue` raises `WebhookRejected`. `create_app(..., webhooks: Mapping[str, WebhookSource] | None = None)`: a source's `secret`, `agent`, `user_id` and `tenant_id`; a delivery's JSON body is the run's task, and each delivery gets a new thread. The webhook route is the one route that authenticates by signature, not by caller. An unknown source is a 404. Reason: section 7 names the route, not who a webhook's run acts for.
- WH1's vectors are signed in the test with the standard library by the Standard Webhooks scheme, checked against the spec's published example, so the module under test never signs its own vectors. Reason: the library ships no test vectors in its package.
- An `Idempotency-Key` names one start per tenant; a repeat on the same thread with the same body returns the first run, another body is a 422. Reason: U68.

## The kit

- `fake_clock` is a `FakeClock` in a file, so worker processes and the test read one time; `worker_pool` runs `tests/workers_scenario.py` processes and logs claims, renewals, releases, `StaleFence`s and statuses to `pool.jsonl`. A frozen worker (SIGSTOP) stands for a holder that stalled past its lease (X7). Reason: "every write the old holder attempts raises `StaleFence`" needs a holder that lives on.

Open edges: none beyond the owning tickets #51, #53, #56, #128 and #181.
