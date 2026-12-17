# 0106 · Worker leases reuse the thread fence

Status: proposed in the arena candidate for #53, 2026-12-17

- `run_leases` holds one queued or leased run per thread, stamped with its code version. Claim locks a queued or expired row with `FOR UPDATE SKIP LOCKED`, bumps `thread_fences.token`, and saves the holder and deadline in that transaction. Ownership and the fence used by stores and checkpoints change together.
- A heartbeat extends a live lease only for its run, holder and token. Release deletes only that ownership record. At the last confirmed deadline the holder stops starting durable steps and its fenced writes fail, so a stalled heartbeat leaves the run available for takeover.
- The queue row carries a start request or a pause's answers and their receipt time. Enqueue publishes data and work atomically. The first LangGraph checkpoint keeps the submitted run id and code version so an answer can recover the version after the paused lease is released.
- A worker uses the lease fence through the existing execution context. It checks the saved state, then starts a run without an input checkpoint, resumes saved work, or releases a settled run or pause. That covers crashes before the first checkpoint, during execution, and after the checkpoint settled.
- Direct execution acquires the session advisory lock. Enqueue takes the corresponding transaction lock briefly and checks the thread fence against the caller's checkpoint observation. Direct acquisition refuses queued threads. This makes the two entry points mutually exclusive and prevents publishing a request based on a superseded state.
- A pooled LangGraph host retained by a worker keeps the Harness pool alive because the host and its stores can outlive the Harness object that built them. `Harness.close()` explicitly closes the pool.
- We rejected a session lock for the duration of a leased run because a frozen session would block takeover. A second fencing counter would duplicate C6. A separate payload write could leave half an enqueue published after a crash.
- A stalled worker becomes eligible for takeover at its last confirmed deadline, even if its database session is alive. The token bump ends its ability to commit writes. A tool call already authorized or in flight can still arrive after takeover, and its arrival has no bound set by the lease. An external service would have to validate the fence to close #123.

## Open edges

#123 tracks external enforcement. #56 owns draining and `NoWorker`. The run API's switch from its in-process runner is a follow-up.
