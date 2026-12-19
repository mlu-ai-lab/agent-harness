"""mem0 as an external memory provider (F3, ADR 0074, ADR 0142): the one module
that imports `mem0` (G2), installed with the optional extra `agent-harness[mem0]`.

Its reads can't be pinned, so each `recall` the model makes is a saved step,
recorded for replay. mem0 has no idempotency key, so `remember` stamps its key
on the memory as metadata and looks for it first: a step that runs again after
a kill finds the memory it wrote and adds nothing (invariant 6). The run's
thread lock keeps two executions from running that step at once (C6).
Before deleting a memory, `forget` preserves its receipt outside the scope
that `recall` reads, so the same write stays idempotent after deletion. Each
scope is a mem0 `user_id`; fact extraction is off (`infer=False`), so mem0
stores the text as given and calls no model.
"""

import asyncio
import hashlib
import os
import threading
import uuid
from collections.abc import Callable, Mapping
from typing import Any

from contract.extras import extra_imports
from contract.memory import (
    MemoryHit,
    MemoryProvider,
    live_memory_thread,
    require_memory_thread_lock,
)

# mem0 reads this once, at import: nothing leaves for its telemetry unless asked.
os.environ.setdefault("MEM0_TELEMETRY", "False")

with extra_imports("mem0"):
    from mem0 import Memory  # after the telemetry default above

# The metadata key that carries a memory's idempotency key (hashed).
KEY = "harness_idempotency_key"


class Mem0Memory(MemoryProvider):
    """mem0's `Memory.from_config(config)`, with fact extraction off."""

    pinned = False
    requires_thread_lock = True

    def __init__(self, config: Mapping[str, Any]):
        self.memory = Memory.from_config(dict(config))
        # mem0's Memory is synchronous and its local stores aren't thread-safe:
        # one call at a time, off the event loop.
        self._lock = threading.Lock()

    async def recall(
        self, scope: str, query: str, *, limit: int = 5
    ) -> list[MemoryHit]:
        """mem0's search in the scope; an empty query lists it (`get_all`)."""
        if limit < 1:
            return []
        scoped = {"user_id": _hashed(scope)}
        if query.strip():
            found = await self._call(
                self.memory.search, query, filters=scoped, top_k=limit
            )
        else:
            found = await self._call(self.memory.get_all, filters=scoped, top_k=limit)
        return [
            MemoryHit(key=str(m["id"]), text=m["memory"], score=m.get("score"))
            for m in found["results"]
        ][:limit]

    async def remember(self, scope: str, text: str, *, idempotency_key: str) -> str:
        return await self._call(self._remember, scope, text, idempotency_key)

    async def forget(self, scope: str, key: str, *, idempotency_key: str) -> None:
        await self._call(self._forget, scope, key)

    def _remember(self, scope: str, text: str, idempotency_key: str) -> str:
        owner, receipt = _hashed(scope), _hashed(idempotency_key)
        written = self._find_write(owner, receipt)
        if written is not None:
            return str(written["id"])
        # Forget saves the receipt before deleting the live memory. Checking
        # in this order also covers a deletion between the two reads.
        forgotten = self._find_write(_receipt_owner(owner), receipt)
        if forgotten is not None:
            return str(forgotten["memory"])
        added = self.memory.add(
            text, user_id=owner, metadata={KEY: receipt}, infer=False
        )
        [result] = added["results"]
        return str(result["id"])

    def _forget(self, scope: str, key: str) -> None:
        try:
            uuid.UUID(key)
        except ValueError:
            return  # never one of mem0's ids: nothing to delete
        owner = _hashed(scope)
        found = self.memory.get(key)
        if found is None or found.get("user_id") != owner:
            return  # gone already, or another scope's: not ours to delete
        receipt = (found.get("metadata") or {}).get(KEY)
        if receipt is not None:
            receipts = _receipt_owner(owner)
            if self._find_write(receipts, receipt) is None:
                saved = self.memory.add(
                    str(found["id"]),
                    user_id=receipts,
                    metadata={KEY: receipt},
                    infer=False,
                )
                if not saved["results"]:
                    raise RuntimeError("mem0 did not save the forget receipt")
        self.memory.delete(key)

    def _find_write(self, owner: str, receipt: str) -> dict[str, Any] | None:
        found = self.memory.get_all(filters={"user_id": owner, KEY: receipt}, top_k=1)[
            "results"
        ]
        return found[0] if found else None

    async def _call[T](self, fn: Callable[..., T], *args: Any, **options: Any) -> T:
        if (thread_id := live_memory_thread.get()) is not None:
            require_memory_thread_lock(thread_id)

        def locked() -> T:
            with self._lock:
                return fn(*args, **options)

        return await asyncio.to_thread(locked)


def _hashed(value: str) -> str:
    """A scope or an idempotency key as mem0 keeps it: its SHA-256. mem0 refuses
    an entity id with spaces and trims one at its ends, and its filters read some
    values as patterns (`*`), so any string the port is given stays exact."""
    return hashlib.sha256(value.encode()).hexdigest()


def _receipt_owner(owner: str) -> str:
    # Ordinary scopes are hex digests and cannot address this mem0 user.
    return f"harness-forgotten-{owner}"
