"""The memory port (F3, ADR 0074, ADR 0142).

A built-in provider (`pinned`) has its reads pinned per run (invariant 10): the
agent's pin step snapshots its scope's memories, and the run's recalls rank
that snapshot with `ranked`, as the built-in provider ranks its own. An
external one has each read saved as a step and recorded for replay. Every write
goes through the ledger with its idempotency key, whichever provider runs.
Memory text is untrusted input (invariant 12).
"""

import re
from collections.abc import Generator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Protocol
from urllib.parse import quote, unquote

from pydantic import BaseModel

from contract.fence import in_force
from contract.leases import held
from kernel.agent import FailClosed
from kernel.context import RunContext

# The most memories one pin holds of a scope, and the longest text one memory
# keeps (ADR 0142): a pin is saved with the run, so both are bounded.
PIN_LIMIT = 1000
MAX_TEXT = 4000

live_memory_thread: ContextVar[str | None] = ContextVar(
    "live_memory_thread", default=None
)


@contextmanager
def live_memory_call(thread_id: str) -> Generator[None]:
    """Identify a run's provider call, including through provider wrappers."""
    token = live_memory_thread.set(thread_id)
    try:
        yield
    finally:
        live_memory_thread.reset(token)


def require_memory_thread_lock(thread_id: str | None = None) -> None:
    """Require the host's shared lock. A worker lease can expire mid-call."""
    fence, lease = in_force(), held()
    if (
        fence is None
        or (thread_id is not None and fence.thread_id != thread_id)
        or (lease is not None and lease.thread_id == fence.thread_id)
    ):
        raise FailClosed("Live mem0 memory requires a shared thread lock")


class MemoryHit(BaseModel):
    key: str
    text: str
    score: float | None = None


class MemoryProvider(Protocol):
    pinned: bool  # True: reads pinned per run (built-in); False: reads recorded

    async def recall(
        self, scope: str, query: str, *, limit: int = 5
    ) -> list[MemoryHit]:
        """The scope's memories that best match `query`, at most `limit`. An
        empty query lists the scope's memories: the pin step's snapshot."""
        raise NotImplementedError

    async def remember(self, scope: str, text: str, *, idempotency_key: str) -> str:
        """Returns the memory's key. The same idempotency key again writes
        nothing new and returns the same key."""
        raise NotImplementedError

    async def forget(self, scope: str, key: str, *, idempotency_key: str) -> None:
        """Deletes the memory; one already gone, or in another scope, is no error."""
        raise NotImplementedError


def scope_key(context: RunContext, agent: str) -> str:
    """The memory scope `context.memory_scope` names, for `agent`.

    `user` is the tenant's user, `tenant` the tenant, `agent` the agent within
    the tenant. A user id is only unique within its tenant, so `user` needs
    both; an agent's name is ours, so `agent` needs no id, and a run with no
    tenant keeps it in a space no named tenant reaches. Each id is quoted, so no
    id can spell another scope's key and tenants never mix.

    Raises FailClosed when the run context lacks the scope's ids.
    """
    scope, user, tenant = context.memory_scope, context.user_id, context.tenant_id
    if scope is None:
        raise FailClosed("Memory needs a scope: the run context's memory_scope")
    if scope == "agent":
        if not agent or tenant == "":
            raise FailClosed(
                "Memory scope 'agent' needs an agent name and no empty tenant"
            )
        own = f"agent:{_quoted(agent)}"
        return own if tenant is None else f"tenant:{_quoted(tenant)}/{own}"
    if not tenant:
        raise FailClosed(f"Memory scope {scope!r} needs the run context's tenant_id")
    if scope == "tenant":
        return f"tenant:{_quoted(tenant)}"
    if not user:
        raise FailClosed("Memory scope 'user' needs the run context's user_id")
    return f"tenant:{_quoted(tenant)}/user:{_quoted(user)}"


def ranked(memories: Mapping[str, str], query: str, *, limit: int) -> list[MemoryHit]:
    """The built-in ranking: how many words of each text start with one of the
    query's words (case-folded, punctuation ignored: "seat" finds "seats", "tea"
    never "instead"), most first, ties by key; texts with none are left out. A
    blank query lists every memory in key order, unscored; a query with no words
    finds nothing.

    Pure, so a pinned recall answers from the pin exactly as the built-in
    provider answers from its store (ADR 0142).
    """
    if not query.strip():
        return [MemoryHit(key=k, text=memories[k]) for k in sorted(memories)][:limit]
    terms = tuple(set(_words(query)))
    scored = []
    for key, text in memories.items():
        score = sum(word.startswith(terms) for word in _words(text))
        if score:
            scored.append((-score, key, text))
    scored.sort()
    return [
        MemoryHit(key=key, text=text, score=float(-score))
        for score, key, text in scored[: max(limit, 0)]
    ]


def _words(text: str) -> list[str]:
    return re.findall(r"\w+", text.casefold())


def scope_tenant(scope: str) -> str | None:
    """The tenant a `scope_key` names, or None for a scope with none (an agent's
    in a tenant-less run, or a string `scope_key` never makes). A store tags
    what it writes with it, so every row a run writes carries its tenant (U63)."""
    first = scope.split("/", 1)[0]
    return (
        unquote(first.removeprefix("tenant:")) if first.startswith("tenant:") else None
    )


def _quoted(value: str) -> str:
    return quote(value, safe="")
