"""Leases: which worker runs which run (S7, #53, #56, ADR 0086).

Runs wait in a small Postgres lease table. A worker claims one with `FOR UPDATE
SKIP LOCKED` and holds a short lease, renewed every few seconds. A worker that
takes over an expired lease gets a higher fencing number, which is the thread's
fence token (C6): every write under the old lease then raises `StaleFence`
(ADR 0060). Each run is stamped with the code version that queued it, and a
worker claims only runs of its own version (#56). Paused runs hold no lease; an
answer, new input or a start queues the run again.

SQLite runs in one process, so only Postgres has a lease store.

A worker runs its leased run inside `leased(lease)`, as the host runs an
execution inside `fenced(fence)`: the host then runs it under the run id the run
was queued with, and with the lease's token as its fence instead of taking the
thread's lock (ADR 0106).
"""

import math
import os
import shlex
import time
from collections.abc import Callable, Generator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Protocol

from pydantic import BaseModel

from contract.fence import Fence, StaleFence

# What the lease table, the worker and the retention job read the time from:
# seconds since the epoch, as time.time gives them. Tests pass a fake one.
type Clock = Callable[[], float]


def deployment_version() -> str | None:
    """The code version of this deployment, when configured."""
    version = os.environ.get("HARNESS_CODE_VERSION")
    if version is not None and not version.strip():
        raise ValueError("HARNESS_CODE_VERSION is set but blank")
    return version


class NoWorker(RuntimeError):
    """The paused run has no eligible worker or cannot resume on this code."""

    def __init__(self, thread_id: str, code_version: str | None, last_step: int):
        version = "untagged code" if code_version is None else f"code {code_version!r}"
        command = f"just fork {shlex.quote(thread_id)} --from {last_step}"
        super().__init__(
            f"No eligible worker for {version} on thread {thread_id!r}. Run {command}"
        )


class Lease(BaseModel):
    thread_id: str
    run_id: str
    worker: str
    token: int  # the thread's fence token (C6): higher on every takeover
    expires_at: float  # by the store's clock


class LeaseStore(Protocol):
    def enqueue(self, thread_id: str, run_id: str, *, code_version: str) -> None:
        raise NotImplementedError

    def claim(self, worker: str, *, code_version: str, ttl_s: float) -> Lease | None:
        """A queued run or an expired lease of `code_version`, taken with `FOR
        UPDATE SKIP LOCKED`; its token is the thread's next fence token."""
        raise NotImplementedError

    def renew(self, lease: Lease, *, ttl_s: float) -> Lease:
        """Raises StaleFence once another worker took the run over."""
        raise NotImplementedError

    def release(self, lease: Lease) -> None:
        raise NotImplementedError


class Hold:
    """A worker's hold on its leased run: the lease, and until when (by
    `time.monotonic`) the worker last knew it held it: its last claim or renewal
    sent, plus `ttl_s`. The worker moves `until` on at each renewal."""

    def __init__(
        self,
        lease: Lease,
        until: float = math.inf,
        release: Callable[[Lease], None] | None = None,
    ):
        self.lease, self.until = lease, until
        self._release = release

    def settle(self) -> None:
        if self._release is not None:
            self._release(self.lease)
            self._release = None


# The hold the current task's execution runs under, as `fenced` keeps a fence.
_hold: ContextVar[Hold | None] = ContextVar("hold", default=None)


@contextmanager
def leased(
    lease: Lease,
    *,
    until: float = math.inf,
    release: Callable[[Lease], None] | None = None,
) -> Generator[Hold]:
    """The host runs the block's execution of `lease.thread_id` as a worker's:
    under the lease's run id, fenced by its token, taking no thread lock."""
    hold = Hold(lease, until, release)
    token = _hold.set(hold)
    try:
        yield hold
    finally:
        _hold.reset(token)


def held() -> Lease | None:
    hold = _hold.get()
    return None if hold is None else hold.lease


def settle_pause(thread_id: str, run_id: str) -> None:
    """Release a worker lease before returning the durable pause to its caller."""
    hold = _hold.get()
    if hold is not None and (hold.lease.thread_id, hold.lease.run_id) == (
        thread_id,
        run_id,
    ):
        hold.settle()


def check_held(fence: Fence) -> None:
    """Raise StaleFence when `fence` is a worker's lease that it couldn't renew
    before it ended: a worker that lost track of its lease stops writing, and so
    starts no new step, even before another worker takes the run over (S7)."""
    hold = _hold.get()
    if (
        hold is not None
        and hold.lease.thread_id == fence.thread_id
        and hold.lease.token == fence.token
        and time.monotonic() >= hold.until
    ):
        raise StaleFence(
            f"The lease on thread {fence.thread_id!r} ended before it was renewed;"
            " nothing was written"
        )
