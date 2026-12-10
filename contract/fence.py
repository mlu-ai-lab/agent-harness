"""One execution per thread (C6, ADR 0050).

`ThreadLock.acquire` gives the execution a `Fence`: its thread id and a token
that grows by one on every acquire of that thread. Every write an execution
makes, to a store or the checkpointer, checks its fence in the same
transaction; a stale fence raises `StaleFence` and writes nothing.
"""

from typing import Protocol

from pydantic import BaseModel


class Fence(BaseModel):
    thread_id: str
    token: int  # grows by one on every acquire of the thread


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
