# 0050 · One execution per thread on Postgres: an advisory lock plus a fencing token

Status: proposed for Mi's review in the M1b spec PR, 2026-12-10 (M1b grilling). Closes the M1b part of #53.

- `ThreadLock.acquire(thread_id)` returns a `Fence(thread_id, token)`; the token grows by one on every acquire of that thread. Reason: a holder that lost its lock can then be told apart from the current one.
- On Postgres the lock is a session advisory lock on a connection held for the execution, and the token is a counter row per thread. Reason: an advisory lock drops when its connection drops, even while its holder still runs (ADR 0012), so the lock alone can't keep a stale holder out.
- Every write an execution makes, to any store or to the checkpointer, checks its token against the thread's current one in the same transaction. A stale token raises `StaleFence` and writes nothing. Reason: without the check the `lock-released-while-running` mutant breaks `RetryableMeansNothingSent` and `BrainSeesLedger`.
- SQLite keeps its `flock` behind the same `ThreadLock` interface, with a token too. Reason: the OS drops a `flock` only when its holder returns or dies, so a SQLite token never goes stale, but hosts code against one interface.
- How a fence reaches each write (bound stores, a parameter, or a context) is the fencing ticket's choice, recorded in its ADR. Reason: the grilling fixed the guarantee, not the plumbing.
- Formal property `StaleFenceNeverWrites`: no write by a holder whose token is stale ever lands. The formal-verify `Fence` model gains the token, and the mutant fails without it. Reason: #53's to-do, and `just formal` is how the repo proves the ledger promises.

Open edges: leased workers (S7, M2) use the same token for their leases (#53's M2 part).
