from collections.abc import Sequence
from typing import Protocol

from pydantic import ValidationError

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


class ApprovalDesk:
    """The host's half of C2, run inside the host's ask step, where I/O belongs.

    A host stamps each request when it first emits it, and settles it with the
    answer that arrived (or `None`). The store answers first, so a recorded
    decision runs even after expiry. An expired request, or an answer for other
    arguments, is stale: the kernel asks again under a new id. An answer that
    isn't a typed `Decision` leaves the question open under the same id. A valid
    answer is recorded before the run goes on.
    """

    def __init__(self, store: ApprovalStore | None, tools: Sequence[ToolSpec] = ()):
        self.store = store
        self.ttl = {tool.name: tool.approval_ttl_s for tool in tools}

    @classmethod
    def of(
        cls, extensions: Sequence[Extension], tools: Sequence[ToolSpec]
    ) -> ApprovalDesk:
        """The desk for one agent: its approvals store and its tools' TTLs."""
        stores = [e.store for e in extensions if isinstance(e, ApprovalsExtension)]
        return cls(stores[0] if stores else None, tools)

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
