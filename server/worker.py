"""Run workers and automatic recovery (S7, #53, #56, ADR 0086).

A worker claims a queued run from the lease table, runs it through its `Host`
and renews its lease every `renew_s` seconds while it runs. A worker that dies
stops renewing; once its lease expires another worker of the same code version
takes the run over with a higher fencing number, so every write the old holder
still makes raises `StaleFence`. Paused runs hold no lease: `answer` queues one
again. Workers are version-tagged: each claims only runs stamped with its own
code version, and a draining worker finishes the runs of its version, then stops.

`submit` and `answer` are the worker-backed start and resume entry points.

How a run reaches a worker (ADR 0106): `submit` saves the start's request with
the host (`LangGraphHost.queue`), which gives it its run id, and queues that run
id in the lease table. On Postgres these writes share a transaction with any
HTTP start key. `answer` saves answers and queues the paused run in one
transaction after checking for a worker of its version. The worker that
claims a run continues it with `Host.resume` inside `leased(lease)`, so the host
runs it under the lease's token and the queued run id: a run with no saved input
starts from its request, any other resumes from its last checkpoint, with the
answers saved for it.

Renewing, releasing and abandoning: the worker renews every `renew_s` while the
run runs. The host releases the lease before returning a durable pause. The
worker releases other leases when the host returns or has a saved terminal
checkpoint. A raised invocation without one schedules a retry or saves a
terminal retry error. A `StaleFence` leaves the lease for takeover. A worker that can't renew
before its lease ends stops starting new steps: each step's first action is a
fenced write (it counts its attempt), and a takeover bumps the thread's token.
"""

import asyncio
import logging
import time
from collections.abc import Mapping
from contextlib import nullcontext
from typing import Protocol, cast
from uuid import uuid4

from contract.fence import StaleFence
from contract.leases import Hold, Lease, LeaseStore, leased
from contract.leases import NoWorker as NoWorker
from contract.run_input import RunTask
from contract.runs import RunRequest
from contract.settings import load_settings
from contract.start_keys import StartKey
from kernel.context import RunContext
from kernel.effects import Choice, Decision
from kernel.ports import Host
from ports.postgres import PostgresLeaseStore, WorkerSession
from runtimes.wiring import Backend

_log = logging.getLogger(__name__)

POLL_S = 0.2  # how often an idle worker looks for a run to claim
_DRAIN_QUIET_S = 1.0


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
        if not code_version.strip():
            raise ValueError("Pass the worker's HARNESS_CODE_VERSION as code_version")
        self.host, self.leases = host, leases
        self.code_version, self.ttl_s, self.renew_s = code_version, ttl_s, renew_s
        self._max_attempts = load_settings().worker_max_attempts
        self._draining = False

    def drain(self) -> None:
        """Leave the serve loop when this version's queued and held work settles."""
        self._draining = True

    async def serve(self, *, drain: bool = False) -> None:
        """Claim and run runs of this worker's code version until cancelled.
        `drain`: claim nothing new of other versions, and stop when none of this
        version is queued or running."""
        if not (self.ttl_s > 0 and self.renew_s > 0):
            raise ValueError("a worker's ttl_s and renew_s are seconds above 0")
        if drain:
            self.drain()
        backend: Backend | None = getattr(self.host, "backend", None)
        control = (
            self.leases
            if isinstance(self.leases, PostgresLeaseStore)
            else backend.leases
            if backend is not None
            else None
        )
        presence = (
            nullcontext()
            if control is None
            else control.worker_session(self.code_version)
        )
        with presence as session:
            await self._serve(session)

    async def _serve(self, session: WorkerSession | None) -> None:
        name = f"worker-{uuid4().hex[:12]}"
        idle_since = time.monotonic()
        while True:
            if self._draining and session is None:
                raise ValueError("Draining requires a Postgres worker session")
            if session is not None:
                await asyncio.to_thread(session.check)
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
                idle_since = time.monotonic()
                await asyncio.sleep(POLL_S)
                continue
            if lease is not None:
                await self._run(lease, until)
                idle_since = time.monotonic()
                continue
            if (
                self._draining
                and session is not None
                and time.monotonic() - idle_since >= _DRAIN_QUIET_S
                and await asyncio.to_thread(session.stop_if_idle)
            ):
                return
            await asyncio.sleep(POLL_S)

    async def _run(self, lease: Lease, until: float) -> None:
        with leased(lease, until=until, release=self.leases.release) as hold:
            renewing = asyncio.create_task(self._renew(hold))
            try:
                try:
                    await self.host.resume(lease.thread_id, {})
                except StaleFence:
                    raise
                except Exception:
                    _log.exception(
                        "run %s of thread %s raised", lease.run_id, lease.thread_id
                    )
                    if await self._retry(lease):
                        return
                # A durable pause already settled before the host returned.
                hold.settle()
            except StaleFence:
                # Another holder took over, or this holder must let its lease expire.
                pass
            except Exception:
                # If even recovery storage is unavailable, preserve expiry takeover.
                _log.exception("could not settle lease for run %s", lease.run_id)
            finally:
                renewing.cancel()
                await asyncio.gather(renewing, return_exceptions=True)

    async def _retry(self, lease: Lease) -> bool:
        checkpoint = getattr(self.host, "checkpoint_outcome", None)
        if checkpoint is not None:
            outcome = await checkpoint(lease.thread_id)
            if outcome is not None and outcome[0] == lease.run_id:
                return False
        backend: Backend | None = getattr(self.host, "backend", None)
        store = (
            self.leases
            if isinstance(self.leases, PostgresLeaseStore)
            else (backend.leases if backend is not None else None)
        )
        if store is None:
            return False
        await asyncio.to_thread(store.retry, lease, max_attempts=self._max_attempts)
        return True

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
        task: RunTask,
        *,
        code_version: str,
        max_cost_usd: float | None = None,
        context: RunContext | None = None,
        timeout_s: float | None = None,
        fresh: bool = False,
        leases: PostgresLeaseStore | None = None,
        start_key: StartKey | None = None,
    ) -> str:
        raise NotImplementedError

    async def deliver(
        self,
        thread_id: str,
        answers: Mapping[str, Decision | Choice],
        *,
        leases: LeaseStore | None = None,
    ) -> RunRequest:
        raise NotImplementedError


async def submit(
    host: Host,
    leases: LeaseStore,
    thread_id: str,
    agent: str,
    task: RunTask,
    *,
    code_version: str,
    max_cost_usd: float | None = None,
    timeout_s: float | None = None,
    context: RunContext | None = None,
    fresh: bool = False,
    start_key: StartKey | None = None,
) -> str:
    """Queue a start of `agent` on `task` in `thread_id`, stamped `code_version`,
    for a worker of that version to run; returns the run id."""
    if not code_version.strip():
        raise ValueError("Pass the producer's HARNESS_CODE_VERSION as code_version")
    atomic = leases if isinstance(leases, PostgresLeaseStore) else None
    run_id = await cast(_Queue, host).queue(
        thread_id,
        agent,
        task,
        code_version=code_version,
        max_cost_usd=max_cost_usd,
        context=context,
        timeout_s=timeout_s,
        leases=atomic,
        start_key=start_key,
        fresh=fresh,
    )
    if not atomic:
        await asyncio.to_thread(
            leases.enqueue, thread_id, run_id, code_version=code_version
        )
    return run_id


async def answer(
    host: Host,
    leases: LeaseStore,
    thread_id: str,
    answers: Mapping[str, Decision | Choice],
) -> None:
    """Save answers to a paused run and queue it again for its code version.
    Raises NoWorker when no worker of that version is left (#56)."""
    await cast(_Queue, host).deliver(thread_id, answers, leases=leases)
