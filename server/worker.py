"""Run workers and automatic recovery (S7, #53, #56, ADR 0086).

A worker claims a queued run from the lease table, runs it through its `Host`
and renews its lease every `renew_s` seconds while it runs. A worker that dies
stops renewing; once its lease expires another worker of the same code version
takes the run over with a higher fencing number, so every write the old holder
still makes raises `StaleFence`. Paused runs hold no lease: `answer` queues one
again. Workers are version-tagged: each claims only runs stamped with its own
code version, and a draining worker finishes the runs of its version, then stops.

`submit` and `answer` are what the start, resume and webhook routes call once
workers run the runs (M2b); the M2b T0 (#180) names them (ADR 0099).

How a run reaches a worker (ADR 0106): `submit` saves the start's request with
the host (`LangGraphHost.queue`), which gives it its run id, and queues that run
id in the lease table; `answer` saves the answers with the host
(`LangGraphHost.deliver`) and queues the paused run again. The worker that
claims a run continues it with `Host.resume` inside `leased(lease)`, so the host
runs it under the lease's token and the queued run id: a run with no saved input
starts from its request, any other resumes from its last checkpoint, with the
answers saved for it.

Renewing, releasing and abandoning: the worker renews every `renew_s` while the
run runs, and releases the lease once the host returns (paused runs hold none)
or raises, unless it raised `StaleFence`: then another worker took the run over,
and the lease is no longer this one's to release. A worker that can't renew
before its lease ends stops starting new steps: each step's first action is a
fenced write (it counts its attempt), and a takeover bumps the thread's token.
"""

import asyncio
import logging
import time
from collections.abc import Mapping
from typing import Protocol, cast
from uuid import uuid4

from contract.fence import StaleFence
from contract.leases import Hold, Lease, LeaseStore, leased
from contract.runs import RunRequest
from kernel.context import RunContext
from kernel.effects import Choice, Decision
from kernel.ports import Host

_log = logging.getLogger(__name__)

POLL_S = 0.2  # how often an idle worker looks for a run to claim


class NoWorker(RuntimeError):
    """No worker of the run's code version is left to run it. The message names
    `just fork <thread> --from <step>`, which moves the run to the current code."""


class Worker:
    def __init__(
        self,
        host: Host,
        leases: LeaseStore,
        *,
        code_version: str,
        ttl_s: float = 15,
        renew_s: float = 5,
    ):
        self.host, self.leases = host, leases
        self.code_version, self.ttl_s, self.renew_s = code_version, ttl_s, renew_s

    async def serve(self, *, drain: bool = False) -> None:
        """Claim and run runs of this worker's code version until cancelled.
        `drain`: claim nothing new of other versions, and stop when none of this
        version is queued or running."""
        if drain:
            raise NotImplementedError("#56: Worker.serve(drain=True) (S7)")
        if not (self.ttl_s > 0 and self.renew_s > 0):
            raise ValueError("a worker's ttl_s and renew_s are seconds above 0")
        name = f"worker-{uuid4().hex[:12]}"
        while True:
            until = time.monotonic() + self.ttl_s  # before the claim is sent
            try:
                lease = await asyncio.to_thread(
                    self.leases.claim,
                    name,
                    code_version=self.code_version,
                    ttl_s=self.ttl_s,
                )
            except Exception:
                _log.warning("can't claim a run", exc_info=True)
                lease = None
            if lease is None:
                await asyncio.sleep(POLL_S)
            else:
                await self._run(lease, until)

    async def _run(self, lease: Lease, until: float) -> None:
        with leased(lease, until=until) as hold:
            renewing = asyncio.create_task(self._renew(hold))
            settled = True
            try:
                await self.host.resume(lease.thread_id, {})
            except StaleFence:
                # Taken over, or not renewed in time: the lease isn't ours to
                # release; it expires, and its next holder resumes the run.
                settled = False
            except Exception:
                _log.exception(
                    "run %s of thread %s raised", lease.run_id, lease.thread_id
                )
            finally:
                renewing.cancel()
            if settled:
                # At once, with no await before it: whoever saw the run pause
                # may look for its lease next, and a paused run holds none.
                self.leases.release(hold.lease)
        await asyncio.gather(renewing, return_exceptions=True)

    async def _renew(self, hold: Hold) -> None:
        while True:
            await asyncio.sleep(self.renew_s)
            until = time.monotonic() + self.ttl_s  # before the renewal is sent
            try:
                hold.lease = await asyncio.to_thread(
                    self.leases.renew, hold.lease, ttl_s=self.ttl_s
                )
                hold.until = until
            except StaleFence:
                return  # taken over: the run's next write raises StaleFence
            except Exception:
                _log.warning(
                    "can't renew the lease on %s", hold.lease.thread_id, exc_info=True
                )


class _Queue(Protocol):
    """What a worker's host adds to `Host` (LangGraphHost on Postgres): the
    queued runs' side of `start` and `resume` (ADR 0106)."""

    async def queue(
        self,
        thread_id: str,
        agent: str,
        task: str,
        *,
        code_version: str,
        max_cost_usd: float | None = None,
        context: RunContext | None = None,
        timeout_s: float | None = None,
    ) -> str:
        raise NotImplementedError

    async def deliver(
        self, thread_id: str, answers: Mapping[str, Decision | Choice]
    ) -> RunRequest:
        raise NotImplementedError


async def submit(
    host: Host,
    leases: LeaseStore,
    thread_id: str,
    agent: str,
    task: str,
    *,
    code_version: str,
    max_cost_usd: float | None = None,
    timeout_s: float | None = None,
    context: RunContext | None = None,
) -> str:
    """Queue a start of `agent` on `task` in `thread_id`, stamped `code_version`,
    for a worker of that version to run; returns the run id."""
    run_id = await cast(_Queue, host).queue(
        thread_id,
        agent,
        task,
        code_version=code_version,
        max_cost_usd=max_cost_usd,
        context=context,
        timeout_s=timeout_s,
    )
    leases.enqueue(thread_id, run_id, code_version=code_version)
    return run_id


async def answer(
    host: Host,
    leases: LeaseStore,
    thread_id: str,
    answers: Mapping[str, Decision | Choice],
) -> None:
    """Save answers to a paused run and queue it again for its code version.
    Raises NoWorker when no worker of that version is left (#56)."""
    request = await cast(_Queue, host).deliver(thread_id, answers)
    leases.enqueue(thread_id, request.run_id, code_version=request.code_version)
