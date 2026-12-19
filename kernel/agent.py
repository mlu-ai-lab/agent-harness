import json
import math
from collections import Counter
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from decimal import ROUND_FLOOR, Decimal, localcontext
from typing import Literal

from pydantic import BaseModel, JsonValue, ValidationError

from kernel.approval import args_hash, choice_problem, request_id, review
from kernel.batch import BrainError, StateNotSerialisable, check_batch, run_batch
from kernel.brain import Brain, Pins, servers
from kernel.charges import COST_SPENT as COST_SPENT
from kernel.charges import SPEND_STOP, ChargedFailure, MeteredCall, step_cost
from kernel.context import RunContext
from kernel.control import CANCELLED as CANCELLED
from kernel.control import TIMEOUT as TIMEOUT
from kernel.control import Boundary, timeout
from kernel.effects import (
    AgentResult,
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
    ModelFailure,
    Question,
    RunAgent,
    ToolFailure,
    ToolSpec,
    Usage,
)
from kernel.ids import RunScope, ask_id, child_path, child_scope
from kernel.pipeline import (
    Block,
    CheckContext,
    Extension,
    NeedsApproval,
    Pipeline,
    Stage,
    most_restrictive,
)
from kernel.ports import ArgsValidator, GateEvents, ModelResult, Runtime
from kernel.spend import SpendCallEffect
from kernel.subagents import (
    Delegation,
    Tally,
    charge,
    cost_shares,
    left,
    shares,
    spend,
)

STRIKES = 3  # the third invalid_args per tool per agent run is permanent (K5)


class FailClosed(Exception):
    pass


class DelegationError(Exception):
    pass


@dataclass
class Agent:
    brain: Brain
    max_steps: int
    extensions: Sequence[Extension]
    max_cost_usd: Decimal | None = None  # this agent's own cost cap (K11)
    pins: Pins = field(default_factory=Pins)  # this run's pin (C3); MCP tools join
    timeout_s: float | None = None

    @property
    def tools(self) -> list[ToolSpec]:
        """The run's tools: the brain's, then those pinned from its MCP servers (P3)."""
        return [
            *self.brain.tools,
            *(t for tools in self.pins.mcp.values() for t in tools),
        ]

    @property
    def mcp_servers(self) -> dict[str, str]:
        """Each pinned MCP tool -> the server it was pinned from (routing, C4)."""
        return {
            tool.name: name for name, tools in self.pins.mcp.items() for tool in tools
        }

    def with_pins(self, pins: Pins) -> Agent:
        """This agent for one run under `pins`, keeping only its own servers' tools.

        Raises FailClosed for a pinned tool named like another of its tools
        (prefixes are F21) or one whose guarantee no extension provides
        (invariant 9): a server's list is only known at the pin step.
        """
        pins = pins.model_copy(
            update={"mcp": {n: pins.mcp.get(n, []) for n in servers(self.brain)}}
        )
        pinned = [tool for tools in pins.mcp.values() for tool in tools]
        used = reserved_names(self.brain)
        for tool in pinned:
            if tool.name in used:
                raise FailClosed(
                    f"{self.brain.name!r}: tool name {tool.name!r} used twice"
                )
            used.add(tool.name)
        have = {c for extension in self.extensions for c in extension.provides}
        missing = required_capabilities(pinned) - have
        if missing:
            raise FailClosed(
                f"{self.brain.name!r}: pinned MCP tools require {sorted(missing)}"
            )
        return replace(self, pins=pins)


@dataclass
class Registry:
    agents: dict[str, Agent]
    run_step_budget: int


def required_capabilities(
    tools: Sequence[ToolSpec], mcp: Sequence[str] = ()
) -> frozenset[str]:
    """What extensions must provide for `tools` and the MCP servers `mcp` (invariant 9).

    A `write` or `irreversible` tool needs `"ledger"`; a `contained` one, which
    acts only inside the run's sandbox, `"ledger"` and `"sandbox"` (F7, ADR 0096);
    a `requires_approval` tool needs `"approvals"`. MCP servers need `"ledger"`:
    their tools are writes unless configured (ADR 0048), and only the pin step
    lists them.
    """
    needed: set[str] = {"ledger"} if mcp else set()
    for tool in tools:
        if tool.risk != "read":
            needed.add("ledger")
        if tool.risk == "contained":
            needed.add("sandbox")
        if tool.requires_approval:
            needed.add("approvals")
    return frozenset(needed)


def reserved_names(brain: Brain) -> set[str]:
    """The names a pinned MCP tool may not take: the brain's tools, the tools it
    shows the model (`model_tools`, optional) and its delegates."""
    names = {tool.name for tool in brain.tools}
    names.update(tool.name for tool in getattr(brain, "model_tools", ()) or ())
    names.update(brain.delegates)
    return names


_NEEDS = {"ledger": "a ledger", "sandbox": "a sandbox", "approvals": "approvals"}


def cost_cap(max_cost_usd: float | None, name: str = "max_cost_usd") -> Decimal | None:
    """A caller's cap in dollars as the kernel's Decimal; raises ValueError.

    The float's shortest repr, so 0.02 is 0.02, not the binary 0.0200000000000000004.
    `name` is the argument the caller set, for the error.
    """
    if max_cost_usd is None:
        return None
    if type(max_cost_usd) not in (int, float) or not math.isfinite(max_cost_usd):
        raise ValueError(f"{name} must be a finite number")
    if max_cost_usd <= 0:
        raise ValueError(f"{name} must be above 0")
    return Decimal(repr(max_cost_usd))


def run_cap(max_cost_usd: float | None, context: RunContext) -> Decimal | None:
    """The root agent's cost cap: the tighter of the run's and its context's
    `budget_usd`; `run_agent` adds the agent's own, so the tightest of the three
    applies (K11, K6). Raises ValueError for either."""
    caps = (cost_cap(max_cost_usd), cost_cap(context.budget_usd, "budget_usd"))
    return min((cap for cap in caps if cap is not None), default=None)


def make_agent(
    brain: Brain,
    *,
    max_steps: int = 50,
    max_cost_usd: float | None = None,
    extensions: Sequence[Extension] = (),
    timeout_s: float | None = None,  # K10; markdown key `timeout_s`
) -> Agent:
    cap = cost_cap(max_cost_usd)
    limit = timeout(timeout_s)
    capabilities = {
        capability for extension in extensions for capability in extension.provides
    }
    if required_capabilities((), servers(brain)) - capabilities:
        raise FailClosed(f"{brain.name!r} names MCP servers and requires a ledger")
    for tool in brain.tools:
        missing = required_capabilities([tool]) - capabilities
        for capability, needs in _NEEDS.items():
            if capability in missing:
                raise FailClosed(f"Tool {tool.name!r} requires {needs}")
    return Agent(
        brain=brain,
        max_steps=max_steps,
        extensions=tuple(extensions),
        max_cost_usd=cap,
        timeout_s=limit,
    )


def build_registry(agents: Sequence[Agent], *, run_step_budget: int = 500) -> Registry:
    """Check the delegation graph at build time; anything unsound fails closed (K4)."""
    if type(run_step_budget) is not int or run_step_budget < 1:
        raise ValueError("run_step_budget must be a positive int")
    registry: dict[str, Agent] = {}
    for agent in agents:
        if agent.brain.name in registry:
            raise DelegationError(f"Agent {agent.brain.name!r} is registered twice")
        registry[agent.brain.name] = agent
    graph = {name: _targets(agent) for name, agent in registry.items()}
    for name, targets in graph.items():
        for target in targets:
            if target not in registry:
                raise DelegationError(
                    f"{name!r} delegates to {target!r}, which is not registered"
                )
    cycle = _cycle(graph)
    if cycle:
        raise DelegationError("Delegation cycle: " + " -> ".join(cycle))
    for name in sorted({target for targets in graph.values() for target in targets}):
        agent = registry[name]
        writes = "ledger" in required_capabilities(
            agent.brain.tools, servers(agent.brain)
        )
        if writes and not any(hasattr(e, "side_effects") for e in agent.extensions):
            raise DelegationError(
                f"Delegate {name!r} has side-effecting tools but no extension that"
                " lists its side effects, so a stopped run couldn't report them"
            )
    return Registry(agents=registry, run_step_budget=run_step_budget)


def _targets(agent: Agent) -> list[str]:
    return list(dict.fromkeys(agent.brain.delegates.values()))


def _cycle(graph: dict[str, list[str]]) -> list[str]:
    """The first cycle found by depth-first search, as a closed path; [] if none."""
    done: set[str] = set()
    trail: list[str] = []

    def visit(name: str) -> list[str]:
        if name in trail:
            return [*trail[trail.index(name) :], name]
        if name in done:
            return []
        trail.append(name)
        for target in graph[name]:
            if found := visit(target):
                return found
        trail.pop()
        done.add(name)
        return []

    for name in graph:
        if found := visit(name):
            return found
    return []


def load_state(brain: Brain, state: BaseModel | Mapping[str, JsonValue]) -> BaseModel:
    """`state` (a brain's own, or its saved JSON) as the brain's current `State`,
    upgraded one version at a time (K8); anything else is a brain bug."""
    try:
        raw = state.model_dump(mode="json") if isinstance(state, BaseModel) else state
        data = json.loads(json.dumps(raw, allow_nan=False))
        target = brain.State.model_fields["v"].default
        version = data["v"]
        if (
            type(version) is not int
            or type(target) is not int
            or not 1 <= version <= target
        ):
            raise ValueError("State must have a supported integer version")
        while version < target:
            data = brain.upgrades[version](data)
            version += 1
            if data["v"] != version:
                raise ValueError("State upgrade must advance exactly one version")
        return brain.State.model_validate_json(json.dumps(data, allow_nan=False))
    except (AttributeError, KeyError, TypeError, ValueError) as exc:
        raise StateNotSerialisable(f"Invalid brain state: {exc}") from exc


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
        tally: Tally | None = None,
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
        self._spent(effect_id, step_cost(result))
        # The call that answered, not lost ones; a free call is no basis.
        answered = result.usage.cost_usd
        if answered and (self.largest is None or answered > self.largest):
            self.largest = answered
        return result

    def _spent(self, effect_id: str, usage: Usage) -> None:
        """Record what a finished call or child cost, for its batch and the run."""
        self.usages[effect_id] = usage
        if self.tally is not None:
            self.tally.add(self._path(effect_id), usage)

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


async def run_agent(
    agent: Agent,
    start: Mapping[str, JsonValue],
    rt: Runtime,
    *,
    budget: int,
    cost: Decimal | None = None,
    validator: ArgsValidator | None = None,
    scope: RunScope,
    events: GateEvents | None = None,
    basis: Decimal | None = None,
    tally: Tally | None = None,
    keep: Callable[[dict[str, JsonValue]], None] | None = None,
) -> AgentResult:
    """Run one agent's loop at `scope` (its run scope: thread, run id, own path)
    from `start`, the state its brain started with, as the version step saved it.

    `budget` caps the steps of this run and its sub-agents. `AgentResult.steps` is
    what the run charged the run-wide budget: its own steps plus every step its
    sub-agents charged (ADR 0010). `cost` caps what they spend on model calls
    (the run's cap, or a child's share); the agent's own cap applies if tighter
    (K11). `AgentResult.usage` is what they spent, summed from the results the
    runtime returned, which on a resume are the saved ones (ADR 0040). `events`
    receives the UI events the loop writes itself (C5); without it, none.
    `basis` is what a model call lost to a kill is charged until this agent has
    saved a call of its own: its parent's largest (ADR 0062). `tally`, the
    run's spend this execution, gets every cost the gate records (ADR 0065).
    `keep`, when the run ends done, gets the brain's final state as JSON: what a
    host keeps for the thread's next run (ADR 0095). The kernel never reads it.
    """
    brain = agent.brain
    gate = _Gate(agent, rt, validator, scope, events, basis, tally)
    state = load_state(brain, start)
    cap = min((c for c in (cost, agent.max_cost_usd) if c is not None), default=None)
    steps = used = 0  # own steps (max_steps); steps charged incl. sub-agents (budget)
    spent = Usage()

    def ended(status: Literal["stopped", "failed"], error: str) -> AgentResult:
        return AgentResult(
            status=status,
            answer=_partial_answer(brain, state),
            steps=used,
            error=error,
            usage=spent,
        )

    control = getattr(rt, "boundary", None)
    fold_input = getattr(brain, "fold_input", None)
    while True:
        exhausted = steps >= agent.max_steps or used >= budget
        effects = [] if exhausted and fold_input is None else brain.decide(state)
        done_now = len(effects) == 1 and isinstance(effects[0], Done)
        kinds: frozenset[str] = frozenset()
        if not scope.path and fold_input is not None and not exhausted:
            if done_now:
                kinds = frozenset({"steer", "follow_up"})
            elif any(isinstance(effect, CallLLM) for effect in effects):
                kinds = frozenset({"steer"})
        boundary = (
            Boundary()
            if control is None
            else control(
                (f"inbox:{steps}",),
                kinds,
                finish=not scope.path and (done_now or exhausted),
            )
        )
        if boundary.stop is not None or exhausted:
            # A model may have announced a batch which will never start.
            outstanding = [
                effect
                for effect in effects
                if isinstance(effect, (CallTool, RunAgent, AskHuman))
            ]
            if outstanding:
                skipped = gate.skip(outstanding, boundary.stop or "step budget spent")
                if boundary.stop is not None and len(outstanding) == len(effects):
                    state = load_state(brain, brain.fold(state, effects, skipped))
            if boundary.stop is not None:
                return ended("stopped", boundary.stop)
            break
        if boundary.messages:
            assert fold_input is not None
            state = load_state(brain, fold_input(state, boundary.messages))
            effects = brain.decide(state)
            if done_now and len(effects) == 1 and isinstance(effects[0], Done):
                raise BrainError(
                    "fold_input must continue an agent that was about to finish"
                )
        if len(effects) == 1 and isinstance(effects[0], Done):
            done = effects[0]
            try:
                json.dumps(done.answer, allow_nan=False)
            except (TypeError, ValueError) as exc:
                raise BrainError("Done answer must be JSON") from exc
            # A `Done` with an error: the brain gave up, and the run fails (K2, A3).
            if done.error is not None:
                return AgentResult(
                    status="failed",
                    answer=done.answer,
                    steps=used,
                    error=done.error,
                    usage=spent,
                )
            if keep is not None:
                keep(state.model_dump(mode="json"))
            return AgentResult(
                status="done", answer=done.answer, steps=used, usage=spent
            )
        remaining = left(cap, spent)
        model_calls = sum(isinstance(effect, CallLLM) for effect in effects)
        window_metered = getattr(rt, "window_metered", False)
        if model_calls and (remaining is not None or window_metered):
            check_batch(effects)  # a cap never hides a brain bug
            if model_calls > 1:  # each could overshoot, not one (ADR 0045)
                bound = "cost cap" if remaining is not None else "spend limit"
                return ended(
                    "failed",
                    f"a batch with {model_calls} model calls can't be held to the"
                    f" {bound}; a capped agent makes one model call per batch",
                )
            if remaining is not None and remaining <= 0:
                return ended("stopped", COST_SPENT)  # the whole batch never starts
        gate.plan(effects, budget - used - 1, remaining)  # this step itself costs one
        try:
            results = gate.settle(effects, await gate.run(effects))
        except ModelFailure as exc:
            # The failed step dispatched work, and its joined children's charges
            # are final: both count, or a failed child could overspend its share.
            used += 1 + gate.charged
            spent += gate.spent()
            if isinstance(exc, ChargedFailure) and exc.spent:
                # Calls lost to kills spent the cap before this one could start.
                return ended("stopped", COST_SPENT)
            if isinstance(exc, ChargedFailure) and exc.spend_stopped:
                return ended("stopped", SPEND_STOP)
            return ended("failed", str(exc))
        steps += 1
        used += 1 + gate.charged
        spent += gate.spent()
        for effect, result in zip(effects, results, strict=True):
            if isinstance(effect, CallLLM) and result.error in (CANCELLED, TIMEOUT):
                return ended("stopped", result.error)
        if any(
            isinstance(effect, RunAgent)
            and isinstance(result.value, dict)
            and result.value.get("status") == "stopped"
            and result.value.get("error") == SPEND_STOP
            for effect, result in zip(effects, results, strict=True)
        ):
            return ended("stopped", SPEND_STOP)
        unpriced = None if cap is None else _no_price(effects, results)
        if unpriced is not None:
            return ended("failed", unpriced)
        state = load_state(brain, brain.fold(state, effects, results))
    reason = (
        "max_steps reached" if steps >= agent.max_steps else "run step budget spent"
    )
    return ended("stopped", reason)


def _no_price(effects: Sequence[Effect], results: list[EffectResult]) -> str | None:
    """Why a capped batch fails, or None: the first call in listed order with no
    price (whatever its tokens), or a child whose usage has tokens and no price."""
    for effect, result in zip(effects, results, strict=True):
        if isinstance(effect, CallLLM):
            answered = ModelResult.model_validate(result.value)
            if answered.usage.cost_usd is None:
                model = answered.model or "the model"
                return f"no price for {model}, so the cost cap can't be enforced"
        elif isinstance(effect, RunAgent):
            used = spend(result)
            if used.cost_usd is None and used != Usage():
                return "a sub-agent called a model with no price, so the cost cap can't be enforced"
    return None


def _partial_answer(brain: Brain, state: BaseModel) -> JsonValue:
    """An optional pure `partial_answer(state)` hook; the kernel never reads state."""
    partial = getattr(brain, "partial_answer", None)
    if partial is None:
        return None
    answer = partial(state)
    try:
        json.dumps(answer, allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise BrainError("Partial answer must be JSON") from exc
    return answer
