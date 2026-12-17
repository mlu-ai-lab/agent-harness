"""mem0 as an external memory provider (F3, ADR 0074): the one module that
imports `mem0` (G2). Its reads can't be pinned, so each is a saved step,
recorded for replay. The stub imports nothing from the library yet: #164 does.
"""

from collections.abc import Mapping
from typing import Any

from contract.memory import MemoryHit, MemoryProvider


class Mem0Memory(MemoryProvider):
    """mem0's `Memory.from_config(config)`, with fact extraction off."""

    pinned = False

    def __init__(self, config: Mapping[str, Any]):
        raise NotImplementedError("#164: Mem0Memory (F3)")

    async def recall(
        self, scope: str, query: str, *, limit: int = 5
    ) -> list[MemoryHit]:
        raise NotImplementedError("#164: Mem0Memory.recall (F3)")

    async def remember(self, scope: str, text: str, *, idempotency_key: str) -> str:
        raise NotImplementedError("#164: Mem0Memory.remember (F3)")

    async def forget(self, scope: str, key: str, *, idempotency_key: str) -> None:
        raise NotImplementedError("#164: Mem0Memory.forget (F3)")
