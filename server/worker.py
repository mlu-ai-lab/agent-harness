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
"""

import asyncio
import logging
import math
import time
from collections.abc import Mapping
from typing import cast
from uuid import uuid4

from contract.fence import StaleFence, fenced
from contract.leases import (
    Lease,
    LeasedFence,
    LeaseStore,
    QueuedAnswers,
    QueuedStart,
    queuing,
)
from kernel.context import RunContext
from kernel.effects import Choice, Decision
from kernel.ports import Host
from runtimes.langgraph import LangGraphHost

_log = logging.getLogger(__name__)
_POLL_S = 0.1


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
        """Claim and run runs of this worker's code version until cancelled."""
        if drain:
            raise NotImplementedError("#56: Worker.serve(drain=True) (S7)")
        if not math.isfinite(self.renew_s) or self.renew_s <= 0:
            raise ValueError("Worker renew_s must be finite and positive")
        if not math.isfinite(self.ttl_s) or self.ttl_s <= 0:
            raise ValueError("Worker ttl_s must be finite and positive")
        worker = str(uuid4())
        while True:
            try:
                lease = await asyncio.to_thread(
                    self.leases.claim,
                    worker,
                    code_version=self.code_version,
                    ttl_s=self.ttl_s,
                )
            except Exception:
                _log.exception("Worker %s could not claim a run", worker)
                lease = None
            if lease is None:
                await asyncio.sleep(min(_POLL_S, self.renew_s))
            else:
                await self._run(lease)

    async def _run(self, lease: Lease) -> None:
        fence = LeasedFence(
            thread_id=lease.thread_id,
            token=lease.token,
            lease=lease,
            code_version=self.code_version,
        )
        heartbeat = asyncio.create_task(self._renew(fence))
        try:
            with fenced(fence):
                action = cast(LangGraphHost, self.host)._queued_action(fence)
                request = lease._request
                if action == "start":
                    assert isinstance(request, QueuedStart)
                    await self.host.start(
                        lease.thread_id,
                        request.agent,
                        request.task,
                        max_cost_usd=request.max_cost_usd,
                        context=request.context,
                        timeout_s=request.timeout_s,
                    )
                elif action == "resume":
                    await self.host.resume(
                        lease.thread_id,
                        request.answers if isinstance(request, QueuedAnswers) else {},
                    )
                fence.check_active()
                self.leases.release(fence.lease)
        except StaleFence:
            pass  # Leave the expired or replaced lease to its next holder.
        except NotImplementedError:
            raise
        except Exception:
            _log.exception("Worker could not settle run %s", lease.run_id)
        finally:
            heartbeat.cancel()
            await asyncio.gather(heartbeat, return_exceptions=True)

    async def _renew(self, fence: LeasedFence) -> None:
        while True:
            await asyncio.sleep(self.renew_s)
            try:
                fence.check_active()
                renewed = await asyncio.to_thread(
                    self.leases.renew,
                    fence.lease,
                    ttl_s=self.ttl_s,
                )
            except StaleFence:
                fence.lost = True
                return
            except Exception:
                _log.exception("Worker could not renew run %s", fence.lease.run_id)
                # The execution checks the last confirmed expiry at each step
                # and write, even when a renewal is waiting for the database.
                continue
            fence.lease = renewed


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
    request = QueuedStart(
        agent=agent,
        task=task,
        max_cost_usd=max_cost_usd,
        timeout_s=timeout_s,
        context=context or RunContext(),
    )
    token = cast(LangGraphHost, host)._validate_submission(thread_id, request)
    run_id = str(uuid4())
    with queuing(request, token):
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
    run_id, code_version, request, token = cast(LangGraphHost, host)._prepare_answers(
        thread_id, answers, time.time()
    )
    with queuing(request, token):
        leases.enqueue(thread_id, run_id, code_version=code_version)
