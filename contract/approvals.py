from collections.abc import Mapping, Sequence
from typing import Protocol, runtime_checkable

from pydantic import BaseModel, JsonValue, ValidationError

from kernel.agent import FailClosed
from kernel.approval import (
    approval_of,
    args_hash,
    choice_problem,
    question_hash,
    review,
)
from kernel.control import StopReason
from kernel.effects import (
    ApprovalRequest,
    AskHuman,
    CallTool,
    Choice,
    Decision,
    EffectResult,
    Question,
    ToolSpec,
)
from kernel.ids import RunScope
from kernel.pipeline import Allow, CheckContext, Extension, NeedsApproval, Stage

__all__ = [
    "ASK_USER",
    "QUESTION_TTL_S",
    "ApprovalDesk",
    "ApprovalStore",
    "ApprovalsExtension",
    "SavedChoice",
    "ShowsArgs",
    "args_hash",
    "question_hash",
    "review",
]

DEFAULT_TTL_S: int = ToolSpec.model_fields["approval_ttl_s"].default
# F9 (ADR 0110): the tool a brain asks its questions through, whose
# `approval_ttl_s` is how long they wait, 7 days unless the agent sets it.
ASK_USER = "ask_user"
QUESTION_TTL_S = 7 * 24 * 3600


class SavedChoice(BaseModel):
    """A question's answer as the approval store keeps it: the `Choice`, bound
    to the question it answered (`question_hash`), as a decision is bound to
    the arguments it approved (F9)."""

    question_hash: str
    choice: Choice | None = None
    stopped: StopReason | None = None


class ApprovalStore(Protocol):
    """Answers by run scope: thread + run id + the effect path of the gated tool
    call, or of the call that asked a question (F9). A decision keeps its M0
    stored form; a question's answer is a `SavedChoice` beside it."""

    def get(self, scope: RunScope) -> Decision | SavedChoice | None:
        raise NotImplementedError

    def put(self, scope: RunScope, decision: Decision | SavedChoice) -> None:
        """Record an answer; the first one recorded for a scope is kept."""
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

    A question (F9) goes through the same desk: stamped with its own time to
    live (the agent's `ask_user` tool's `approval_ttl_s`, 7 days by default),
    answered from the store first, stale once expired, and settled by a typed
    `Choice` that names one of its options or gives free text; anything else
    leaves it open under the same id. Nothing is shown for a question.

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
        extension = None if request is None else self.shows.get(request.tool)
        if request is None or extension is None:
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
        extension = None if request is None else self.shows.get(request.tool)
        if request is None or extension is None:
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

    async def cancel(self, effect: AskHuman, reason: StopReason) -> EffectResult:
        """Settle an open request without ever authorizing its tool."""
        existing = await self.decide(effect, None, 0)
        if existing is not None:
            return existing
        request = effect.request
        if isinstance(request, Question):
            if self.store is not None:
                self.store.put(
                    request.scope,
                    SavedChoice(question_hash=question_hash(request), stopped=reason),
                )
            return EffectResult(
                effect_id=effect.effect_id, error_kind="permanent", error=reason
            )
        denial = Decision(
            approved=False,
            args_hash=request.args_hash,
            approver="harness",
            message=reason,
        )
        settled = self._record(effect, denial, denial)
        shown = self.shows.get(request.tool)
        if shown is not None:
            args = {
                key: value
                for key, value in request.args.items()
                if key != shown.shows[request.tool]
            }
            bound = Decision.model_validate(settled.value).model_copy(
                update={"args_hash": args_hash(request.tool, args)}
            )
            return _answered(effect, bound)
        return settled

    def stamp(self, effect: AskHuman, now: float) -> AskHuman:
        """Set `expires_at` once, when the request is first emitted."""
        request = effect.request
        if request.expires_at is not None:
            return effect
        expires = request.model_copy(update={"expires_at": now + self._ttl(request)})
        return effect.model_copy(update={"request": expires})

    def asked_at(self, request: ApprovalRequest | Question) -> float | None:
        """When `stamp` stamped `request`, read back from its `expires_at`."""
        if request.expires_at is None:
            return None
        return request.expires_at - self._ttl(request)

    def _ttl(self, request: ApprovalRequest | Question) -> int:
        if isinstance(request, Question):
            return self.ttl.get(ASK_USER, QUESTION_TTL_S)
        return self.ttl.get(request.tool, DEFAULT_TTL_S)

    def settle(
        self, effect: AskHuman, answer: object | None, now: float
    ) -> EffectResult | None:
        """The ask's result, or `None` while the question stays open."""
        request = effect.request
        if isinstance(request, Question) and self.store is not None:
            saved = self.store.get(request.scope)
            if (
                isinstance(saved, SavedChoice)
                and saved.stopped
                and saved.question_hash == question_hash(request)
            ):
                return EffectResult(
                    effect_id=effect.effect_id,
                    error_kind="permanent",
                    error=saved.stopped,
                )
        recorded = self._recorded(effect)
        if recorded is not None:
            return _answered(effect, recorded)
        if request.expires_at is not None and now > request.expires_at:
            what = "question" if isinstance(request, Question) else "approval request"
            return _stale(effect, f"the {what} expired")
        if answer is None:
            return None
        if isinstance(request, Question):
            choice = _choice(request, answer)
            if choice is None:
                return None  # not an answer to it; ask the same question again
            saved = SavedChoice(question_hash=question_hash(request), choice=choice)
            return self._record(effect, saved, choice)
        try:
            decision = Decision.model_validate(answer, strict=True)
        except ValidationError:
            return None  # a typed Decision is required; ask the same question again
        if review(request, decision) == "stale":
            return _stale(effect, "the decision was for other arguments")
        return self._record(effect, decision, decision)

    def _record(
        self, effect: AskHuman, saved: Decision | SavedChoice, answer: Decision | Choice
    ) -> EffectResult:
        """Record a valid answer before the run goes on; the store keeps the first."""
        if self.store is None:
            return _answered(effect, answer)
        self.store.put(effect.request.scope, saved)
        recorded = self._recorded(effect)
        if recorded is None:
            raise FailClosed(f"Another answer is recorded for {effect.request.scope}")
        return _answered(effect, recorded)

    def _recorded(self, effect: AskHuman) -> Decision | Choice | None:
        """The answer recorded for this exact request: same scope, and the same
        arguments or question."""
        if self.store is None:
            return None
        request = effect.request
        saved = self.store.get(request.scope)
        if isinstance(request, Question):
            if isinstance(saved, SavedChoice) and (
                saved.question_hash == question_hash(request)
            ):
                return saved.choice
            return None
        if not isinstance(saved, Decision) or review(request, saved) == "stale":
            return None
        return saved


def _choice(question: Question, answer: object) -> Choice | None:
    """`answer` as a typed Choice that answers `question`, or None."""
    try:
        choice = Choice.model_validate(answer, strict=True)
    except ValidationError:
        return None
    return None if choice_problem(question, choice) else choice


def _answered(effect: AskHuman, decision: Decision | Choice) -> EffectResult:
    return EffectResult(
        effect_id=effect.effect_id, value=decision.model_dump(mode="json")
    )


def _stale(effect: AskHuman, why: str) -> EffectResult:
    # Nothing happened, so asking again is safe: `retryable`, never a strike.
    return EffectResult(
        effect_id=effect.effect_id, error_kind="retryable", error=f"Stale: {why}"
    )
