"""Screen effects before dispatch and settle the outcomes the gate owns."""

from collections import Counter
from collections.abc import Awaitable, Sequence
from decimal import ROUND_FLOOR, Decimal, localcontext
from typing import TYPE_CHECKING

from pydantic import ValidationError

from kernel.approval import args_hash, choice_problem, request_id, review
from kernel.batch import BrainError, check_batch, run_batch
from kernel.control import Boundary
from kernel.effects import (
    ApprovalRequest,
    AskHuman,
    CallLLM,
    CallTool,
    Choice,
    Decision,
    Done,
    Effect,
    EffectResult,
    ErrorKind,
    Question,
    RunAgent,
    ToolFailure,
    Usage,
)
from kernel.ids import RunScope, ask_id, child_path, child_scope
from kernel.pipeline import (
    Block,
    CheckContext,
    NeedsApproval,
    Pipeline,
    Stage,
    most_restrictive,
)
from kernel.ports import (
    AddUsage,
    ArgsValidator,
    ChargedFailure,
    GateEvents,
    MeteredCall,
    ModelResult,
    Runtime,
    SpendCallEffect,
)
from kernel.subagents import Delegation, charge, cost_shares, shares, spend

if TYPE_CHECKING:
    from kernel.agent import Agent


STRIKES = 3  # the third invalid_args per tool per agent run is permanent (K5)


class FailClosed(Exception):
    pass


# A call waiting for its approval, or a brain's question (F9), with its ask
# number and the request it is asked under.
type _Held = tuple[CallTool | AskHuman, int, ApprovalRequest | Question]


class _Gate(Runtime):
    """The pipeline's pure stages, run in the loop for every CallTool (K7, ADR 0002).

    Counts live here, not in brain state: they are rebuilt identically on replay.

    The gate also writes the UI events only it can (C5): it announces every call
    and delegation it screens (a no-op when the model step already showed it), and
    the result of every call it settles itself, a rejection or a denial, which no
    tool step will. It runs inside the agent's own durable step (a sub-agent's
    step, or the run), whose body re-runs until it completes; the events' keys
    make a re-run write nothing new.
    """

    def __init__(
        self,
        agent: Agent,
        rt: Runtime,
        validator: ArgsValidator | None,
        scope: RunScope,
        events: GateEvents | None,
        basis: Decimal | None = None,
        tally: AddUsage | None = None,
    ):
        self.configured, self.rt, self.validator, self.scope = (
            agent,
            rt,
            validator,
            scope,
        )
        self.specs = {tool.name: tool for tool in agent.tools}
        self.mcp_servers = agent.mcp_servers
        self.extensions = Pipeline(list(agent.extensions))
        self.allowlist = Pipeline(
            [e for e in agent.extensions if e.stage == Stage.ALLOWLIST]
        )
        self.policy = Pipeline(
            [e for e in agent.extensions if e.stage != Stage.ALLOWLIST]
        )
        self.calls: Counter[str] = Counter()  # calls per tool that passed the checks
        self.strikes: Counter[str] = Counter()  # invalid_args results per tool
        self.delegates = frozenset(agent.brain.delegates.values())
        self.shares: dict[str, int] = {}  # this batch's budget share per delegation
        self.charged = 0  # steps this batch's children used, summed as they finish
        self.costs: dict[str, Decimal | None] = {}  # this batch's cost shares
        self.order: list[str] = []  # this batch's effect ids, in listed order
        self.usages: dict[str, Usage] = {}  # each finished call's or child's usage
        # What a lost model call is charged (ADR 0062): the most a saved call of
        # this agent cost, its parent's when delegated included; and per batch,
        # that basis and what the batch's capped model call may draw on.
        self.largest = self.basis = basis
        self.left: Decimal | None = None
        self.events = events
        self.tally = tally  # the run's spend this execution, for a pause (ADR 0065)

    def _path(self, effect_id: str) -> tuple[str, ...]:
        return child_path(self.scope.path, effect_id)

    def _settled(self, effect: CallTool | RunAgent, result: EffectResult) -> None:
        """A result the kernel decided itself reaches the UI on the call it answers."""
        if self.events is None:
            return
        call_id = effect.call.id if isinstance(effect, CallTool) else None
        self.events.result(self.scope, self._path(effect.effect_id), call_id, result)

    def llm(self, effect: CallLLM) -> Awaitable[ModelResult]:
        view = self.extensions.model_view(effect.messages)
        called = effect.model_copy(update={"messages": view})
        if self.left is not None:  # capped: the host charges calls lost to kills
            called = MeteredCall(**dict(called), left=self.left, basis=self.basis)
        elif getattr(self.rt, "window_metered", False):
            called = SpendCallEffect(**dict(called), basis=self.basis)
        return self._metered(effect.effect_id, self.rt.llm(called))

    async def _metered(
        self, effect_id: str, pending: Awaitable[ModelResult]
    ) -> ModelResult:
        try:
            result = await pending  # the saved result on a replay or a resume
        except ChargedFailure as failure:  # no answer, but its lost calls count
            self._spent(effect_id, failure.lost)
            raise
        self._spent(effect_id, result.total_usage)
        # The call that answered, not lost ones; a free call is no basis.
        answered = result.usage.cost_usd
        if answered and (self.largest is None or answered > self.largest):
            self.largest = answered
        return result

    def _spent(self, effect_id: str, usage: Usage) -> None:
        """Record what a finished call or child cost, for its batch and the run."""
        self.usages[effect_id] = usage
        if self.tally is not None:
            self.tally(self._path(effect_id), usage)

    def tool(self, effect: CallTool) -> Awaitable[EffectResult]:
        return self.rt.tool(effect)  # reached only by calls that passed `_screen`

    def plan(
        self, effects: Sequence[Effect], remaining: int, cost: Decimal | None
    ) -> None:
        """Give this batch's delegations their shares of `remaining` steps and of
        `cost` dollars, in listed order."""
        accepted = [
            e.effect_id
            for e in effects
            if isinstance(e, RunAgent) and e.agent in self.delegates
        ]
        self.shares, self.charged = shares(accepted, remaining), 0
        self.costs = cost_shares(accepted, cost)
        self.basis, self.left = self.largest, None
        if cost is not None:  # the batch's model call draws on what shares leave
            with localcontext(rounding=ROUND_FLOOR):
                given = sum(
                    (c for c in self.costs.values() if c is not None), Decimal(0)
                )
                self.left = cost - given

    def spent(self) -> Usage:
        """What this batch's finished calls and children spent, summed in listed
        order, so the finish order can't change the sum."""
        found = (self.usages[i] for i in self.order if i in self.usages)
        return sum(found, Usage())

    def agent(self, effect: RunAgent) -> Awaitable[EffectResult]:
        if effect.agent not in self.delegates:  # like a tool it wasn't given
            rejected = EffectResult(
                effect_id=effect.effect_id,
                error_kind="invalid_args",
                error=f"{effect.agent!r} is not a delegate of"
                f" {self.configured.brain.name!r}",
            )
            self._settled(effect, rejected)
            return _ready(rejected)
        delegation = Delegation(
            effect_id=effect.effect_id,
            agent=effect.agent,
            task=effect.task,
            budget=self.shares[effect.effect_id],
            cost=self.costs[effect.effect_id],
            basis=self.basis,
        )
        return self._charged(effect.effect_id, self.rt.agent(delegation))

    async def _charged(
        self, effect_id: str, pending: Awaitable[EffectResult]
    ) -> EffectResult:
        result = await pending
        self.charged += charge(result)  # a sum: the finish order can't change it
        self._spent(effect_id, spend(result))
        return result

    def ask(self, effects: list[AskHuman]) -> Awaitable[list[EffectResult]]:
        return self.rt.ask(effects)

    def is_control_flow(self, exc: BaseException) -> bool:
        return self.rt.is_control_flow(exc)

    async def run(self, effects: Sequence[Effect]) -> list[EffectResult]:
        """One brain batch: siblings, then one ask, then the approved calls (C2).

        A gated call becomes a kernel-issued AskHuman that joins the batch's
        other questions in one ask, after its siblings finish. A brain's own
        question (F9) joins the same ask, stamped with its run scope and id by
        the kernel, never by the brain. A stale answer is asked again under the
        next ask number, which depends only on the runtime's saved answers, so
        replay numbers it the same. Approved calls run together once every
        question of the batch is settled; a question's answer, a `Choice`, is
        the brain's result for it: advice, never control.
        """
        effect_ids = check_batch(effects)
        self.order, self.usages = effect_ids, {}
        if self.events is not None:
            for effect in effects:
                if isinstance(effect, (CallTool, RunAgent)):
                    self.events.announce_effect(
                        self.scope, self._path(effect.effect_id), effect
                    )
        results: dict[str, EffectResult] = {}
        held: dict[str, _Held] = {}
        first: list[Effect] = []
        for effect in effects:
            if isinstance(effect, CallTool):
                outcome = self._screen(effect)
                if isinstance(outcome, EffectResult):
                    results[effect.effect_id] = outcome
                    self._settled(effect, outcome)
                    continue
                self.calls[effect.call.name] += 1
                if isinstance(outcome, ApprovalRequest):
                    held[effect.effect_id] = (effect, 0, outcome)
                    effect = _ask(effect, 0, outcome)
            elif isinstance(effect, AskHuman) and isinstance(effect.request, Question):
                question = self._question(effect, 0)
                held[effect.effect_id] = (effect, 0, question)
                effect = _ask(effect, 0, question)
            elif isinstance(effect, AskHuman):  # the run scope is the kernel's
                scope = child_scope(self.scope, effect.effect_id)
                request = effect.request.model_copy(update={"scope": scope})
                effect = effect.model_copy(update={"request": request})
            first.append(effect)
        asked_ids = [request_id(e.request) for e in first if isinstance(e, AskHuman)]
        if len(set(asked_ids)) != len(asked_ids):  # answers apply by request id
            raise BrainError(f"Duplicate approval ids in one batch: {asked_ids}")
        answers = {r.effect_id: r for r in await run_batch(first, self)}
        approved: list[CallTool] = []
        while held:
            stale: dict[str, _Held] = {}
            for effect_id, (effect, number, request) in held.items():
                answer = answers.pop(ask_id(effect.effect_id, number))
                if isinstance(effect, AskHuman):  # a question: its type is Question
                    assert isinstance(request, Question)
                    choice = _choice(answer, request)
                    if answer.error_kind == "permanent":
                        results[effect_id] = answer.model_copy(
                            update={"effect_id": effect_id}
                        )
                    elif choice is None:
                        asked = self._question(effect, number + 1)
                        stale[effect_id] = (effect, number + 1, asked)
                    else:
                        value = choice.model_dump(mode="json")
                        results[effect_id] = EffectResult(
                            effect_id=effect_id, value=value
                        )
                    continue
                assert isinstance(request, ApprovalRequest)
                decision = _decision(answer)
                review_outcome = (
                    "stale" if decision is None else review(request, decision)
                )
                if review_outcome == "approved":
                    approved.append(effect)
                elif review_outcome == "denied" and decision is not None:
                    results[effect_id] = _denial(effect, decision)
                    self._settled(effect, results[effect_id])
                else:
                    asked = self._request(effect, number + 1, request.reason)
                    stale[effect_id] = (effect, number + 1, asked)
            held = stale
            if held:
                asks = [_ask(*question) for question in held.values()]
                answers |= {r.effect_id: r for r in await run_batch(asks, self)}
        if approved:
            control = getattr(self.rt, "boundary", None)
            key = ("approved", *(e.effect_id for e in approved))
            boundary = Boundary() if control is None else control(key)
            if boundary.stop is None:
                settled = await run_batch(approved, self)
            else:
                settled = self.skip(approved, boundary.stop)
            answers |= {r.effect_id: r for r in settled}
        merged = answers | results
        return [merged[effect_id] for effect_id in effect_ids]

    def skip(self, effects: Sequence[Effect], reason: str) -> list[EffectResult]:
        """Close the calls a model proposed at the boundary where the run stops."""
        settled = []
        for effect in effects:
            if isinstance(effect, Done):
                continue
            result = EffectResult(
                effect_id=effect.effect_id, error_kind="permanent", error=reason
            )
            if isinstance(effect, (CallTool, RunAgent)):
                if self.events is not None:
                    self.events.announce_effect(
                        self.scope, self._path(effect.effect_id), effect
                    )
                self._settled(effect, result)
            settled.append(result)
        return settled

    def _question(self, effect: AskHuman, number: int) -> Question:
        """A brain's question, stamped by the kernel (F9): its run scope is the
        asking effect's (so the asking agent's path), and its id
        `<effect path>/ask:<n>`, unique across parallel sub-agents as an
        approval id is. The host stamps its expiry when it first emits it."""
        scope = child_scope(self.scope, effect.effect_id)
        assert isinstance(effect.request, Question)
        return effect.request.model_copy(
            update={
                "scope": scope,
                "question_id": ask_id("/".join(scope.path), number),
                "expires_at": None,
            }
        )

    def _request(self, effect: CallTool, number: int, reason: str) -> ApprovalRequest:
        """The question for one exact call, bound to its arguments and run scope.

        The approval id is `<tool effect path>/ask:<n>`: `<tool effect id>/ask:<n>`
        for the root agent (K7), and unique across parallel sub-agents.
        """
        call = effect.call
        scope = child_scope(self.scope, effect.effect_id)
        return ApprovalRequest(
            approval_id=ask_id("/".join(scope.path), number),
            scope=scope,
            target_call_id=call.id,
            tool=call.name,
            args=call.args,
            args_hash=args_hash(call.name, call.args),
            reason=reason,
        )

    def _screen(self, effect: CallTool) -> EffectResult | ApprovalRequest | None:
        """Allowlist → validate → guardrails and checks → approval (invariant 8).

        A result means rejected; a request means the call waits for a human.
        """
        call = effect.call

        def reject(kind: ErrorKind, error: str) -> EffectResult:
            return EffectResult(
                effect_id=effect.effect_id, error_kind=kind, error=error
            )

        spec = self.specs.get(call.name)
        if spec is None:
            return reject("invalid_args", f"Unknown tool {call.name!r}")
        ctx = CheckContext(
            spec=spec,
            agent=self.configured.brain.name,
            path=self._path(effect.effect_id),
            call_counts=dict(self.calls),
            mcp_server=self.mcp_servers.get(call.name),
        )
        allowed = self.allowlist.check(effect, ctx)
        if isinstance(allowed, Block):  # invariant 11: not given means invalid_args
            return reject("invalid_args", allowed.reason)
        if self.validator is None:
            raise FailClosed("Tool calls require an ArgsValidator")
        errors = self.validator.validate(spec.input_schema, call.args)
        if errors:
            return reject("invalid_args", "; ".join(errors))
        try:  # NaN, infinity or non-JSON values have no canonical JSON (C2)
            args_hash(call.name, call.args)
        except ToolFailure as failure:
            return reject(failure.kind, str(failure))
        verdict = most_restrictive([allowed, self.policy.check(effect, ctx)])
        if isinstance(verdict, Block):
            return reject("permanent", verdict.reason)
        if isinstance(verdict, NeedsApproval):
            if "approvals" not in self.extensions.provides:
                raise FailClosed(
                    f"{call.name!r} needs approval but approvals aren't loaded"
                )
            return self._request(effect, 0, verdict.reason)
        return None

    def settle(
        self, effects: Sequence[Effect], results: list[EffectResult]
    ) -> list[EffectResult]:
        """Count invalid_args strikes in listed order, so siblings' timing never matters."""
        settled = []
        for effect, result in zip(effects, results, strict=True):
            if isinstance(effect, CallTool) and result.error_kind == "invalid_args":
                self.strikes[effect.call.name] += 1
                if self.strikes[effect.call.name] >= STRIKES:
                    result = result.model_copy(
                        update={
                            "error_kind": "permanent",
                            "error": f"{result.error} (invalid_args strike {self.strikes[effect.call.name]})",
                        }
                    )
            settled.append(result)
        return settled


async def _ready(result: EffectResult) -> EffectResult:
    return result


def _ask(
    effect: CallTool | AskHuman, number: int, request: ApprovalRequest | Question
) -> AskHuman:
    """The kernel-issued question for a gated call or a brain's question; its
    effect id is positional."""
    return AskHuman(effect_id=ask_id(effect.effect_id, number), request=request)


def _choice(answer: EffectResult, question: Question) -> Choice | None:
    """The typed Choice that answers `question` in an ask's result; anything
    else (stale, untyped or not one of its options) is asked again."""
    if answer.error_kind is not None:
        return None
    try:
        choice = Choice.model_validate(answer.value, strict=True)
    except ValidationError:
        return None
    return None if choice_problem(question, choice) else choice


def _decision(answer: EffectResult) -> Decision | None:
    """The typed Decision in an ask's result; anything else is a stale answer."""
    if answer.error_kind is not None:
        return None
    try:
        return Decision.model_validate(answer.value, strict=True)
    except ValidationError:
        return None


def _denial(effect: CallTool, decision: Decision) -> EffectResult:
    """A denial reaches the model as a permanent tool error; the run goes on."""
    error = f"Denied by {decision.approver}"
    if decision.message:
        error += f": {decision.message}"
    return EffectResult(effect_id=effect.effect_id, error_kind="permanent", error=error)
