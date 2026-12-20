"""Triggers (S5, #181, ADRs 0087 and 0120): one run per start key.

The harness has no scheduler. A schedule outside (Cloud Scheduler, a CronJob,
GitHub Actions; see docs/triggers.md) calls the start route with an
`Idempotency-Key` derived from the schedule and its fire time, and a webhook
sender's `webhook-id` is its delivery's key, so a trigger fired twice starts one
run. `idempotent_start` does that for both routes over a `StartKeys` store:

- The first request claims the key (tenant, key) and starts the run; once the
  run started it settles the key with the run's id. A start that fails releases
  the key, so the next attempt starts afresh with the same key.
- A repeat with the same request returns the first run's id (and its thread),
  waiting while the first start is still under way, concurrent repeats
  included; after `wait_s` it is a 409 and the client tries again. The same key
  with another request is a 422.
- A claim unsettled for `stale_s` belongs to a claimant that died. Its run, if
  it started, is the first `RUN_STARTED` on its thread after the claim, and
  settles the key; otherwise the next request takes the claim over and starts
  the run itself.

A request is its canonical JSON's sha256 (`request_hash`); the store never
holds its body.
"""

import asyncio
import hashlib
import json
import time
from collections.abc import Awaitable, Callable, Mapping

from pydantic import JsonValue

from contract.start_keys import StartKey, StartKeys
from server.runs import Conflict, Invalid

WAIT_S = 30  # how long a repeat waits for the first start before its 409
POLL_S = 0.05  # how often a waiting repeat reads the key again
STALE_S = 60  # an unsettled claim this old belongs to a claimant that died

type Started = dict[str, JsonValue]  # {run_id, status}


def request_hash(request: Mapping[str, JsonValue]) -> str:
    canonical = json.dumps(
        request, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )
    return hashlib.sha256(canonical.encode()).hexdigest()


async def idempotent_start(
    keys: StartKeys,
    *,
    tenant_id: str,
    key: str,
    request: str,
    thread_id: str,
    start: Callable[[str], Awaitable[Started]],
    status: Callable[[str, str], Awaitable[str]],
    started: Callable[[str, int], Awaitable[str | None]],
    after: Callable[[str], Awaitable[int]],
    start_claimed: Callable[[str, StartKey], Awaitable[Started]] | None = None,
    wait_s: float = WAIT_S,
    poll_s: float = POLL_S,
    stale_s: float = STALE_S,
    clock: Callable[[], float] = time.time,
) -> tuple[str, Started]:
    """-> (thread_id, {run_id, status}) of the one run `key` starts.

    `start(thread)` starts the run; `status(thread, run)` reads a run's status;
    `started(thread, after)` is the run id of the first `RUN_STARTED` on the
    thread after outbox sequence number `after`, or None; `after(thread)` is
    the thread's last sequence number now."""

    async def run(thread: str, claimed_at: float) -> tuple[str, Started]:
        try:
            if start_claimed is None:
                result = await start(thread)
            else:
                claim = StartKey(
                    tenant_id=tenant_id,
                    key=key,
                    request=request,
                    thread_id=thread,
                    after=-1,
                    claimed_at=claimed_at,
                    run_id=None,
                )
                result = await start_claimed(thread, claim)
        except BaseException:
            await asyncio.to_thread(keys.release, tenant_id, key, claimed_at=claimed_at)
            raise
        if start_claimed is None:
            await asyncio.to_thread(keys.settle, tenant_id, key, str(result["run_id"]))
        return thread, result

    async def found(thread: str, run_id: str) -> tuple[str, Started]:
        return thread, {"run_id": run_id, "status": await status(thread, run_id)}

    deadline = time.monotonic() + wait_s
    while True:
        held = await asyncio.to_thread(keys.get, tenant_id, key)
        if held is None:
            now = clock()
            mark = -1 if start_claimed else await after(thread_id)
            held = await asyncio.to_thread(
                keys.claim,
                tenant_id,
                key,
                request=request,
                thread_id=thread_id,
                after=mark,
                claimed_at=now,
            )
            if held is None:
                return await run(thread_id, now)
        if held.request != request:
            raise Invalid(f"Idempotency key {key!r} was used for another request")
        if held.run_id is not None:
            return await found(held.thread_id, held.run_id)
        now = clock()
        if held.claimed_at < now - stale_s:
            run_id = (
                None if held.after == -1 else await started(held.thread_id, held.after)
            )
            if run_id is not None:
                await asyncio.to_thread(keys.settle, tenant_id, key, run_id)
                return await found(held.thread_id, run_id)
            mark = -1 if start_claimed else await after(held.thread_id)
            if await asyncio.to_thread(
                keys.take_over,
                tenant_id,
                key,
                stale_before=now - stale_s,
                claimed_at=now,
                after=mark,
            ):
                return await run(held.thread_id, now)
            continue
        if time.monotonic() > deadline:
            raise Conflict(f"A start with idempotency key {key!r} is still under way")
        await asyncio.sleep(poll_s)
