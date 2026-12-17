from collections.abc import Mapping, Sequence
from typing import Protocol, runtime_checkable

from pydantic import JsonValue, ValidationError

from kernel.agent import FailClosed
from kernel.approval import approval_of, args_hash, review
from kernel.effects import (
    ApprovalRequest,
    AskHuman,
    CallTool,
    Decision,
    EffectResult,
    ToolSpec,
)
from kernel.ids import RunScope
from kernel.pipeline import Allow, CheckContext, Extension, NeedsApproval, Stage

__all__ = [
    "ApprovalDesk",
    "ApprovalStore",
    "ApprovalsExtension",
    "ShowsArgs",
    "args_hash",
    "review",
]

DEFAULT_TTL_S: int = ToolSpec.model_fields["approval_ttl_s"].default


class ApprovalStore(Protocol):
    """Decisions by run scope: thread + run id + the gated tool call's effect path."""

    def get(self, scope: RunScope) -> Decision | None:
        raise NotImplementedError

    def put(self, scope: RunScope, decision: Decision) -> None:
        """Record a decision; the first one recorded for a scope is kept."""
        raise NotImplementedError


class ApprovalsExtension:
    """Gates `requires_approval` tools (C2). The kernel issues the question."""

    stage = Stage.APPROVAL
    provides = frozenset({"approvals"})

    def __init__(self, store: ApprovalStore):
        self.store = store

    def check(self, call: CallTool, ctx: CheckContext) -> Allow | NeedsApproval:
        if ctx.spec.requires_approval:
            return NeedsApproval(reason=f"{ctx.spec.name} requires approval")
        return Allow()


@runtime_checkable
class ShowsArgs(Protocol):
    """An extension whose tools' approvals show an argument the call doesn't carry:
    what the call will do, read when the question is asked (ADR 0104).

    `shows` maps each such tool to the argument its requests gain; `shown` reads
    its value for one request (I/O, so the desk calls it inside the host's ask
    step). The workspace shows `apply_changes`'s patch this way.
    """

    shows: Mapping[str, str]

    async def shown(self, request: ApprovalRequest) -> JsonValue:
        raise NotImplementedError


class ApprovalDesk:
    """The host's half of C2, run inside the host's ask step, where I/O belongs.

    A host stamps each request when it first emits it, and settles it with the
    answer that arrived (or `None`). The store answers first, so a recorded
    decision runs even after expiry. An expired request, or an answer for other
    arguments, is stale: the kernel asks again under a new id. An answer that
    isn't a typed `Decision` leaves the question open under the same id. A valid
    answer is recorded before the run goes on.

    For a tool a `ShowsArgs` extension shows, hosts call `show` after `stamp` and
    `decide` instead of `settle` (ADR 0104): the request shown to the human
    carries the shown argument, and its hash covers it. An answer is stale when
    the argument reads differently by the time it arrives; a valid one is
    recorded as the human gave it, and the kernel gets it bound to the call's
    own arguments, the request the kernel issued.
    """

    def __init__(
        self,
        store: ApprovalStore | None,
        tools: Sequence[ToolSpec] = (),
        shows: Sequence[ShowsArgs] = (),
    ):
        self.store = store
        self.ttl = {tool.name: tool.approval_ttl_s for tool in tools}
        self.shows = {tool: e for e in shows for tool in e.shows}

    @classmethod
    def of(
        cls, extensions: Sequence[Extension], tools: Sequence[ToolSpec]
    ) -> ApprovalDesk:
        """The desk for one agent: its approvals store, its tools' TTLs and the
        extensions that show arguments."""
        stores = [e.store for e in extensions if isinstance(e, ApprovalsExtension)]
        shows = [e for e in extensions if isinstance(e, ShowsArgs)]
        return cls(stores[0] if stores else None, tools, shows)

    async def show(self, effect: AskHuman) -> AskHuman:
        """`effect` with its shown argument read and hashed in; unchanged for a
        tool nothing shows. Hosts call it once, when they first emit the request."""
        request = approval_of(effect.request)
        extension = self.shows.get(request.tool)
        if extension is None:
            return effect
        key = extension.shows[request.tool]
        args = {**request.args, key: await extension.shown(request)}
        shown = request.model_copy(
            update={"args": args, "args_hash": args_hash(request.tool, args)}
        )
        return effect.model_copy(update={"request": shown})

    async def decide(
        self, effect: AskHuman, answer: object | None, now: float
    ) -> EffectResult | None:
        """`settle` for a request `show` may have changed: an arriving answer is
        stale when the shown argument changed since, and a decision reaches the
        kernel bound to the call's own arguments."""
        request = approval_of(effect.request)
        extension = self.shows.get(request.tool)
        if extension is None:
            return self.settle(effect, answer, now)
        key = extension.shows[request.tool]
        settled = answer is None or self._recorded(effect) is not None
        if not settled and await extension.shown(request) != request.args.get(key):
            return _stale(effect, f"its {key} changed after it was asked")
        result = self.settle(effect, answer, now)
        if result is None or result.error_kind is not None:
            return result
        decision = Decision.model_validate(result.value)
        own = {name: value for name, value in request.args.items() if name != key}
        bound = decision.model_copy(update={"args_hash": args_hash(request.tool, own)})
        return _answered(effect, bound)

    def stamp(self, effect: AskHuman, now: float) -> AskHuman:
        """Set `expires_at` once, when the request is first emitted."""
        request = approval_of(effect.request)
        if request.expires_at is not None:
            return effect
        ttl = self.ttl.get(request.tool, DEFAULT_TTL_S)
        expires = request.model_copy(update={"expires_at": now + ttl})
        return effect.model_copy(update={"request": expires})

    def asked_at(self, request: ApprovalRequest) -> float | None:
        """When `stamp` stamped `request`, read back from its `expires_at`."""
        if request.expires_at is None:
            return None
        return request.expires_at - self.ttl.get(request.tool, DEFAULT_TTL_S)

    def settle(
        self, effect: AskHuman, answer: object | None, now: float
    ) -> EffectResult | None:
        """The ask's result, or `None` while the question stays open."""
        request = approval_of(effect.request)
        recorded = self._recorded(effect)
        if recorded is not None:
            return _answered(effect, recorded)
        if request.expires_at is not None and now > request.expires_at:
            return _stale(effect, "the approval request expired")
        if answer is None:
            return None
        try:
            decision = Decision.model_validate(answer, strict=True)
        except ValidationError:
            return None  # a typed Decision is required; ask the same question again
        if review(request, decision) == "stale":
            return _stale(effect, "the decision was for other arguments")
        if self.store is None:
            return _answered(effect, decision)
        self.store.put(request.scope, decision)
        recorded = self._recorded(effect)
        if recorded is None:
            raise FailClosed(f"Another decision is recorded for {request.scope}")
        return _answered(effect, recorded)

    def _recorded(self, effect: AskHuman) -> Decision | None:
        """The decision recorded for this exact call: same scope and arguments."""
        if self.store is None:
            return None
        request = approval_of(effect.request)
        decision = self.store.get(request.scope)
        if decision is None or review(request, decision) == "stale":
            return None
        return decision


def _answered(effect: AskHuman, decision: Decision) -> EffectResult:
    return EffectResult(
        effect_id=effect.effect_id, value=decision.model_dump(mode="json")
    )


def _stale(effect: AskHuman, why: str) -> EffectResult:
    # Nothing happened, so asking again is safe: `retryable`, never a strike.
    return EffectResult(
        effect_id=effect.effect_id, error_kind="retryable", error=f"Stale: {why}"
    )
