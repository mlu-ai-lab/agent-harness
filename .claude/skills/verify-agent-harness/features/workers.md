# Workers: a killed worker's run finished by another (J5)

Runs are queued in a Postgres lease table and run by worker processes. A worker holds a short, renewed lease on the run it runs; when it dies, the lease expires and another worker of the same code version takes the run over with a higher fencing number and finishes it, with nothing finished run again (S7, #53, ADR 0086).

## Sub-features

- `workers-postgres`: one step, `run`, starts two worker processes from `tests/workers.py`'s `WorkerPool` on a fresh schema. `w1` claims the `counter` run and is killed (`CRASH_AT=tool:step:b`) in its second step; `w2`, idle until then, claims nothing while the lease lasts, then takes the run over once the pool's file clock is moved past it and finishes it.
- Checks: `w1` exited 9; the run is done with `a b`; the claim log shows `w1` then `w2`, with a higher token; `step:b` ran twice (the step in flight), `step:a` and every model call once.

## How to get to it (user POV)

- Queue runs with `server.worker.submit` (the start route does when workers run the runs), and run `server.worker.Worker(host, PostgresLeaseStore(url), code_version=...).serve()` in each worker process.

## Driving it with verify.py

Preconditions:

- `just postgres` and `TEST_DATABASE_URL`, as for the `postgres` journey.

- Run `$V drive workers`. Expect `PASS workers.postgres`; `PENDING` names the `#53` stub until it lands.
- **Proof.** `evidence/workers.postgres/step-01-run.json` holds the claims, the run's status and the execution counts; the scratch snapshot holds `pool/pool.jsonl`, each worker's log line by line.

## Gotchas

- The lease table reads the pool's `FakeClock` (a file), so the test moves time on instead of waiting 15 seconds; a real deployment uses `time.time`.
- A frozen holder (alive, past its lease) is X7's case in `tests/crash/test_workers.py`, not this journey.
