"""The memory port (F3, ADR 0074).

A built-in provider (`pinned`) has its reads pinned per run (invariant 10); an
external one has each read saved as a step and recorded for replay. Every write
goes through the ledger with its idempotency key, whichever provider runs.
"""

from typing import Protocol

from pydantic import BaseModel

from kernel.context import RunContext


class MemoryHit(BaseModel):
    key: str
    text: str
    score: float | None = None


class MemoryProvider(Protocol):
    pinned: bool  # True: reads pinned per run (built-in); False: reads recorded

    async def recall(
        self, scope: str, query: str, *, limit: int = 5
    ) -> list[MemoryHit]:
        raise NotImplementedError

    async def remember(self, scope: str, text: str, *, idempotency_key: str) -> str:
        """Returns the memory's key."""
        raise NotImplementedError

    async def forget(self, scope: str, key: str, *, idempotency_key: str) -> None:
        raise NotImplementedError


def scope_key(context: RunContext, agent: str) -> str:
    """The memory scope `context.memory_scope` names, for `agent`.

    Raises FailClosed when the run context lacks the scope's ids.
    """
    raise NotImplementedError("#164: scope_key (F3)")
