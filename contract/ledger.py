from typing import Literal, Protocol

from pydantic import BaseModel, JsonValue

from kernel.effects import EffectResult, ToolCall, ToolFailure
from kernel.pipeline import Stage
from kernel.ports import ToolContext, ToolPort


class LedgerEntry(BaseModel):
    status: Literal["started", "done"]
    result: EffectResult | None = None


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


class LedgerExtension:
    stage = Stage.LEDGER
    provides = frozenset({"ledger"})

    def __init__(self, store: LedgerStore):
        self.store = store

    def wrap_tools(self, tools: ToolPort) -> ToolPort:
        return _LedgeredTools(self.store, tools)


class _LedgeredTools(ToolPort):
    """A write or irreversible call, checked against the ledger (C1, invariant 6).

    Runs inside the tool's durable step, so a call that crashed after sending is
    still `started` on replay. The key is claimed before the tool runs and only
    this layer decides whether a failure may have happened.
    """

    def __init__(self, store: LedgerStore, tools: ToolPort):
        self.store, self.tools = store, tools

    async def run(self, call: ToolCall, ctx: ToolContext) -> JsonValue:
        if ctx.spec.risk == "read":  # no side effect to protect
            return await self.tools.run(call, ctx)
        key = ctx.idempotency_key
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
