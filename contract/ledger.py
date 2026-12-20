from collections.abc import Sequence
from typing import Literal, Protocol, runtime_checkable

from pydantic import BaseModel, JsonValue

from kernel.agent import FailClosed
from kernel.effects import EffectResult, SideEffect, ToolCall, ToolFailure
from kernel.ids import RunScope, idempotency_key
from kernel.pipeline import Stage
from kernel.ports import ToolContext, ToolPort


class LedgerEntry(BaseModel):
    status: Literal["started", "done"]
    result: EffectResult | None = None


class LedgerRecord(BaseModel):
    """An entry with the effect path and tool it was claimed for."""

    path: tuple[str, ...]
    tool: str
    entry: LedgerEntry


class LedgerStore(Protocol):
    def get(self, key: str) -> LedgerEntry | None:
        raise NotImplementedError

    def start(self, key: str) -> None:
        """Claim a new key; raises KeyError if an entry already exists."""
        raise NotImplementedError

    def finish(self, key: str, result: EffectResult) -> None:
        """Mark a started key done; a done entry is never overwritten."""
        raise NotImplementedError

    def clear(self, key: str) -> None:
        """Remove a started key; a done entry is never cleared."""
        raise NotImplementedError


@runtime_checkable
class LedgerIndex(Protocol):
    """Optional: the run scope and tool behind each key, so a run can list by path."""

    def record(self, key: str, scope: RunScope, tool: str) -> None:
        """Remember what `key` was derived from; recording twice changes nothing."""
        raise NotImplementedError

    def under(self, scope: RunScope) -> list[LedgerRecord]:
        """Entries of scope's thread and run whose path starts with `scope.path`.

        Ordered by path. Only keys that were recorded and have an entry are listed.
        """
        raise NotImplementedError


class LedgerExtension:
    stage = Stage.LEDGER
    provides = frozenset({"ledger"})

    def __init__(self, store: LedgerStore):
        self.store = store
        self.index = store if isinstance(store, LedgerIndex) else None

    def wrap_tools(self, tools: ToolPort) -> ToolPort:
        return _LedgeredTools(self.store, self.index, tools)

    def side_effects(self, scope: RunScope) -> list[SideEffect]:
        """What ran or may have run under `scope.path` (K4), from the ledger alone.

        Started is `unknown_outcome`. Done is `done`, except a stored `permanent`
        error, which is `unknown_outcome`: the ledger can't tell a refusal from a
        failure after the side effect (a non-JSON result). A stored `invalid_args`
        never reached the service and isn't listed.
        """
        if self.index is None:  # an empty list would read as "nothing ran"
            raise FailClosed("This ledger store can't list side effects by path")
        listed = []
        for record in self.index.under(scope):
            result = record.entry.result
            if record.entry.status == "started":
                status = "unknown_outcome"
            elif result is None or result.error_kind is None:
                status = "done"
            elif result.error_kind == "invalid_args":
                continue
            else:
                status = "unknown_outcome"
            listed.append(SideEffect(path=record.path, tool=record.tool, status=status))
        return listed


class _LedgeredTools(ToolPort):
    """A write or irreversible call, checked against the ledger (C1, invariant 6).

    Runs inside the tool's durable step, so a call that crashed after sending is
    still `started` on replay. The key is claimed before the tool runs and only
    this layer decides whether a failure may have happened.
    """

    def __init__(self, store: LedgerStore, index: LedgerIndex | None, tools: ToolPort):
        self.store, self.index, self.tools = store, index, tools

    async def run(self, call: ToolCall, ctx: ToolContext) -> JsonValue:
        if ctx.spec.risk == "read":  # no side effect to protect
            return await self.tools.run(call, ctx)
        key = ctx.idempotency_key
        if ctx.spec.risk == "irreversible" and key != idempotency_key(ctx.scope):
            raise ToolFailure(
                "invalid_args",
                f"{call.name} requires the idempotency key for its effect scope",
                nothing_sent=True,
            )
        if self.index is not None:
            # Before the claim: a crash between the two leaves an index row with no
            # entry, which lists nothing; the other order could hide a started call.
            self.index.record(key, ctx.scope, call.name)
        entry = self._claim(key)
        if entry is not None and entry.status == "done" and entry.result is not None:
            if entry.result.error_kind is not None:
                raise ToolFailure(entry.result.error_kind, entry.result.error or "")
            return entry.result.value
        if entry is not None and not ctx.spec.idempotent:
            raise ToolFailure(
                "unknown_outcome", f"{call.name} may have run before; reconcile"
            )
        effect_id = ctx.scope.path[-1]
        try:
            value = await self.tools.run(call, ctx)
        except ToolFailure as failure:
            if failure.kind in ("invalid_args", "permanent"):
                error = EffectResult(
                    effect_id=effect_id, error_kind=failure.kind, error=str(failure)
                )
                self.store.finish(key, error)
                raise
            if failure.kind == "retryable" and failure.nothing_sent and entry is None:
                self.store.clear(key)  # our own claim, and nothing went out
                raise
            # It may have happened (a send, or an earlier attempt): stays started.
            raise ToolFailure("unknown_outcome", str(failure)) from failure
        self.store.finish(key, EffectResult(effect_id=effect_id, value=value))
        return value

    def _claim(self, key: str) -> LedgerEntry | None:
        """None when this call claimed the key; otherwise the entry that was there."""
        while (entry := self.store.get(key)) is None:
            try:
                self.store.start(key)
                return None
            except KeyError:  # another worker claimed it between get and start
                continue
        return entry


def merge(lists: Sequence[Sequence[SideEffect]]) -> list[SideEffect]:
    """One entry per path, ordered by path; if sources disagree, unknown wins."""
    merged: dict[tuple[str, ...], SideEffect] = {}
    for side_effects in lists:
        for side in side_effects:
            if merged.get(side.path, side).status == "unknown_outcome":
                side = side.model_copy(update={"status": "unknown_outcome"})
            merged[side.path] = side
    return [merged[path] for path in sorted(merged)]
