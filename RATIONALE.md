# Issue #53 arena candidate

Codex wrote this candidate for S7, DB11, X7 and J5.

## Design

- Postgres migration adds `run_leases(thread_id, run_id, code_version, request, worker, token, expires_at)` and a claim index. The thread primary key allows one queued or leased run per thread. A claim selects a row of the worker’s version with `FOR UPDATE SKIP LOCKED` and bumps the existing C6 fence in the same transaction. Renew checks the current holder and its deadline after taking the row lock. Release matches the holder, token, run and live deadline.
- `submit` generates a run id and attaches the start request to `enqueue` through a private context. `answer` attaches the typed answers, the open question IDs and their receipt time. Enqueue saves the request with the row and verifies that the thread fence still matches the caller’s snapshot. The lease carries the request and its store clock as private data. The public method signatures, serialized lease fields and four-method store protocol stay as specified.
- The worker invokes the usual `Host.start` or `Host.resume` inside the lease’s C6 fence. The first checkpoint saves the submitted id and version. Recovery reads that checkpoint to distinguish a first start from a replay, and releases a settled run or pause. Invocation state is task-local so an old invocation and its replacement can share a host instance without sharing pause state or tracing state.
- A heartbeat uses a separate thread for the synchronous store call. If it fails, the worker keeps the last confirmed deadline. Durable step entry and fenced transactions check that deadline. Claims and writes continue to serialize on the same token row, so takeover waits for transactions already holding the token’s share lock. Sandbox recovery and trace continuity use the existing checkpoint and replay paths.
- A temporary `Harness` can hand its pooled host to a worker. The host now owns automatic pool cleanup after a successful build, and `Harness.close()` still allows explicit cleanup. This addresses the existing host construction path used by DB11 and X7 without changing the kit.

## Alternatives considered

- Holding the advisory lock during worker execution would block takeover when a process stalls while its connection stays open. Instead enqueue briefly coordinates with direct callers, and worker ownership runs entirely through the lease.
- A separate worker token would require another check at every store and checkpoint. The lease uses C6’s token and transaction ordering.
- Saving request data and publishing the queue entry separately would create a crash gap. One row commits both together.
- Cancelling a tool on expiry cannot retract a request the service already received. A lease fences further database writes and step entry. #123 remains open for service-side fencing.

## Verification

The required runs use the provided Postgres URL and isolated schemas. Output and journey evidence are under the checkout’s `.arena/` directory.

- The new unit suite passed all six tests. It exercises expiry without takeover, failed renewal, stale release after a replacement, exclusion with direct callers, admission against a changed thread, and recovery at the first checkpoint and at a pause. It also cancels a worker while its heartbeat is shutting down.
- `uv run pytest -q tests/contract/test_leases.py tests/crash/test_workers.py tests/spec/test_workers.py` passed in 116.90 seconds. DB11 and X7 accounted for 10 passes. X19 and U67 were the two expected failures for #56.
- `just check` passed lint, formatting, type checking, and the layer check. Its fast suite reported 1,098 passed, four skipped, 137 expected failures, 120 deselected, and six warnings.
- J5 returned `PASS workers.postgres`. The verdict and process logs are at `.arena/verify/20261217T222841-6/evidence/workers.postgres/`.
- The targeted TLC run checked 3,125,518 distinct states with no violation of `StaleFenceNeverWrites`, `LiveLeaseKeepsHolder` or `LeaseTokenMatches`.
- `just formal sync` refreshed the coverage hashes. `just formal` exited 0 with all results matching `checks.toml`. It caught all 36 mutants, including `lock-released-while-running` and `lease-takeover-without-token`.
- `just verify` reported 35 passes and two pending journeys (exit 2). The chat reference agent (#159) and the server input endpoint (#179) reached their existing stubs. The full journey evidence is at `.arena/verify/20261217T222303-9/evidence/`.
