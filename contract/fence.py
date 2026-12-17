"""One execution per thread (C6, ADR 0050, ADR 0060).

`ThreadLock.acquire` gives the execution a `Fence`: its thread id and a token
that grows by one on every acquire of that thread. Every write an execution
makes, to a store or the checkpointer, checks its fence in the same
transaction; a stale fence raises `StaleFence` and writes nothing.

The fence reaches each write through `fenced`: the host runs an execution
inside it, and every store reads `in_force()` in its write transaction, so the
stores keep their signatures and are shared by every thread. A write with no
fence in force (PlainHost, a store used directly) checks nothing.
"""

from collections.abc import Generator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Protocol

from pydantic import BaseModel


class Fence(BaseModel):
    thread_id: str
    token: int  # grows by one on every acquire of the thread

    def check_active(self) -> None:
        """An advisory lock has no deadline. Leased fences also check expiry."""


class ThreadBusy(RuntimeError):
    """Another `start` or `resume` is running this thread, here or in another process."""


class StaleFence(RuntimeError):
    """A write under a token older than the thread's current one."""


class ThreadLock(Protocol):
    def acquire(self, thread_id: str) -> Fence:
        """Raises ThreadBusy while another execution holds the thread."""
        raise NotImplementedError

    def release(self, fence: Fence) -> None:
        raise NotImplementedError


# Per asyncio task and thread: a task, and every task it starts, sees the fence
# its execution set; concurrent executions of other threads see their own.
_fence: ContextVar[Fence | None] = ContextVar("fence", default=None)


@contextmanager
def fenced(fence: Fence) -> Generator[None]:
    """Every write made in the block, and in tasks it starts, checks `fence`."""
    token = _fence.set(fence)
    try:
        yield
    finally:
        _fence.reset(token)


def in_force() -> Fence | None:
    return _fence.get()


def check(fence: Fence, current: int | None) -> None:
    """Raise StaleFence unless `current`, the thread's token as the write's
    transaction reads it (None: never acquired there), is the fence's."""
    if current != fence.token:
        raise StaleFence(
            f"Thread {fence.thread_id!r} was taken by another execution"
            f" (token {current}, this one's {fence.token}); nothing was written"
        )
    fence.check_active()
