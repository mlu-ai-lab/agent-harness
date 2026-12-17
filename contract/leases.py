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

from collections.abc import Callable, Generator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Protocol

from pydantic import BaseModel

# What the lease table, the worker and the retention job read the time from:
# seconds since the epoch, as time.time gives them. Tests pass a fake one.
type Clock = Callable[[], float]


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


# The lease the current task's execution runs under, as `fenced` keeps a fence.
_lease: ContextVar[Lease | None] = ContextVar("lease", default=None)


@contextmanager
def leased(lease: Lease) -> Generator[None]:
    """The host runs the block's execution of `lease.thread_id` as a worker's:
    under the lease's run id, fenced by its token, taking no thread lock."""
    token = _lease.set(lease)
    try:
        yield
    finally:
        _lease.reset(token)


def held() -> Lease | None:
    return _lease.get()
