"""Leases: which worker runs which run (S7, #53, #56, ADR 0086).

Runs wait in a small Postgres lease table. A worker claims one with `FOR UPDATE
SKIP LOCKED` and holds a short lease, renewed every few seconds. A worker that
takes over an expired lease gets a higher fencing number, which is the thread's
fence token (C6): every write under the old lease then raises `StaleFence`
(ADR 0060). Each run is stamped with the code version that queued it, and a
worker claims only runs of its own version (#56). Paused runs hold no lease; an
answer, new input or a start queues the run again.

SQLite runs in one process, so only Postgres has a lease store.
"""

import time
from collections.abc import Callable, Generator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Literal, Protocol

from pydantic import BaseModel, Field, PrivateAttr, TypeAdapter

from contract.fence import Fence, StaleFence
from kernel.context import RunContext
from kernel.effects import Choice, Decision

# What the lease table, the worker and the retention job read the time from:
# seconds since the epoch, as time.time gives them. Tests pass a fake one.
type Clock = Callable[[], float]


class QueuedStart(BaseModel):
    kind: Literal["start"] = "start"
    agent: str
    task: str
    max_cost_usd: float | None = None
    timeout_s: float | None = None
    context: RunContext = Field(default_factory=RunContext)


class QueuedAnswers(BaseModel):
    kind: Literal["answer"] = "answer"
    answers: dict[str, Decision | Choice]
    received_at: float
    open_ids: frozenset[str]


type RunRequest = QueuedStart | QueuedAnswers
request_codec = TypeAdapter(RunRequest)
queued_request: ContextVar[tuple[RunRequest, int | None] | None] = ContextVar(
    "queued_request", default=None
)


@contextmanager
def queuing(request: RunRequest, observed_token: int | None) -> Generator[None]:
    """Give enqueue its durable request through the existing LeaseStore port."""
    token = queued_request.set((request, observed_token))
    try:
        yield
    finally:
        queued_request.reset(token)


class Lease(BaseModel):
    thread_id: str
    run_id: str
    worker: str
    token: int  # the thread's fence token (C6): higher on every takeover
    expires_at: float  # by the store's clock
    _request: RunRequest | None = PrivateAttr(default=None)
    _clock: Clock = PrivateAttr(default=time.time)


class LeasedFence(Fence):
    """The fence and request carried into one host invocation by a worker."""

    lease: Lease
    code_version: str
    lost: bool = False
    _entered: bool = PrivateAttr(default=False)

    def check_active(self) -> None:
        if self.lost or self.lease._clock() >= self.lease.expires_at:
            self.lost = True
            raise StaleFence(f"Lease for run {self.lease.run_id!r} is no longer live")


class LeaseStore(Protocol):
    def enqueue(self, thread_id: str, run_id: str, *, code_version: str) -> None:
        raise NotImplementedError

    def claim(self, worker: str, *, code_version: str, ttl_s: float) -> Lease | None:
        """A queued run or an expired lease of `code_version`, taken with `FOR
        UPDATE SKIP LOCKED`; its token is the thread's next fence token."""
        raise NotImplementedError

    def renew(self, lease: Lease, *, ttl_s: float) -> Lease:
        """Raises StaleFence once the lease has expired or been replaced."""
        raise NotImplementedError

    def release(self, lease: Lease) -> None:
        raise NotImplementedError
