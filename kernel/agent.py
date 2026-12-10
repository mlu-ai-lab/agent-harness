import json
from collections import Counter
from collections.abc import Awaitable, Mapping, Sequence
from dataclasses import dataclass

from pydantic import BaseModel, JsonValue, ValidationError

from kernel.approval import args_hash, review
from kernel.batch import BrainError, StateNotSerialisable, check_batch, run_batch
from kernel.brain import Brain
from kernel.effects import (
    AgentResult,
    ApprovalRequest,
    AskHuman,
    CallLLM,
    CallTool,
    Decision,
    Done,
    Effect,
    EffectResult,
    ErrorKind,
    ModelFailure,
    RunAgent,
    ToolFailure,
    ToolSpec,
)
from kernel.events import Events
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
from kernel.ports import ArgsValidator, ModelResult, Runtime
from kernel.subagents import Delegation, charge, shares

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


@dataclass
class Registry:
    agents: dict[str, Agent]
    run_step_budget: int


def required_capabilities(tools: Sequence[ToolSpec]) -> frozenset[str]:
    """What extensions must provide for `tools` (invariant 9).

    A `write` or `irreversible` tool needs `"ledger"`; a `requires_approval` tool
    needs `"approvals"`.
    """
    needed: set[str] = set()
    for tool in tools:
        if tool.risk != "read":
            needed.add("ledger")
        if tool.requires_approval:
            needed.add("approvals")
    return frozenset(needed)


_NEEDS = {"ledger": "a ledger", "approvals": "approvals"}


def make_agent(
    brain: Brain,
    *,
    max_steps: int = 50,
    max_cost_usd: float | None = None,
    extensions: Sequence[Extension] = (),
) -> Agent:
    if max_cost_usd is not None:
        raise NotImplementedError("#49: make_agent(max_cost_usd)")
    capabilities = {
        capability for extension in extensions for capability in extension.provides
    }
    for tool in brain.tools:
        missing = required_capabilities([tool]) - capabilities
        for capability, needs in _NEEDS.items():
            if capability in missing:
                raise FailClosed(f"Tool {tool.name!r} requires {needs}")
    return Agent(brain=brain, max_steps=max_steps, extensions=tuple(extensions))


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
        writes = "ledger" in required_capabilities(agent.brain.tools)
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
        events: Events,
    ):
        self.configured, self.rt, self.validator, self.scope = (
            agent,
            rt,
            validator,
            scope,
        )
        self.specs = {tool.name: tool for tool in agent.brain.tools}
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
        self.events = events

    def _path(self, effect_id: str) -> tuple[str, ...]:
        return child_path(self.scope.path, effect_id)

    def _settled(self, effect: CallTool | RunAgent, result: EffectResult) -> None:
        """A result the kernel decided itself reaches the UI on the call it answers."""
        call_id = effect.call.id if isinstance(effect, CallTool) else None
        self.events.result(self.scope, self._path(effect.effect_id), call_id, result)

    def llm(self, effect: CallLLM) -> Awaitable[ModelResult]:
        view = self.extensions.model_view(effect.messages)
        return self.rt.llm(effect.model_copy(update={"messages": view}))

    def tool(self, effect: CallTool) -> Awaitable[EffectResult]:
        return self.rt.tool(effect)  # reached only by calls that passed `_screen`

    def plan(self, effects: Sequence[Effect], remaining: int) -> None:
        """Give this batch's delegations their shares of `remaining`, in listed order."""
        accepted = [
            e.effect_id
            for e in effects
            if isinstance(e, RunAgent) and e.agent in self.delegates
        ]
        self.shares, self.charged = shares(accepted, remaining), 0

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
        )
        return self._charged(self.rt.agent(delegation))

    async def _charged(self, pending: Awaitable[EffectResult]) -> EffectResult:
        result = await pending
        self.charged += charge(result)  # a sum: the finish order can't change it
        return result

    def ask(self, effects: list[AskHuman]) -> Awaitable[list[EffectResult]]:
        return self.rt.ask(effects)

    def is_control_flow(self, exc: BaseException) -> bool:
        return self.rt.is_control_flow(exc)

    async def run(self, effects: Sequence[Effect]) -> list[EffectResult]:
        """One brain batch: siblings, then one ask, then the approved calls (C2).

        A gated call becomes a kernel-issued AskHuman that joins the batch's
        other questions in one ask, after its siblings finish. A stale answer is
        asked again under the next ask number, which depends only on the
        runtime's saved answers, so replay numbers it the same. Approved calls
        run together once every question of the batch is settled.
        """
        effect_ids = check_batch(effects)
        for effect in effects:
            if isinstance(effect, (CallTool, RunAgent)):
                self.events.announce_effect(
                    self.scope, self._path(effect.effect_id), effect
                )
        results: dict[str, EffectResult] = {}
        held: dict[str, tuple[CallTool, int, ApprovalRequest]] = {}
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
            elif isinstance(effect, AskHuman):  # the run scope is the kernel's
                scope = child_scope(self.scope, effect.effect_id)
                request = effect.request.model_copy(update={"scope": scope})
                effect = effect.model_copy(update={"request": request})
            first.append(effect)
        interrupts = [e.request.approval_id for e in first if isinstance(e, AskHuman)]
        if len(set(interrupts)) != len(interrupts):  # answers apply by interrupt id
            raise BrainError(f"Duplicate interrupt ids in one batch: {interrupts}")
        answers = {r.effect_id: r for r in await run_batch(first, self)}
        approved: list[CallTool] = []
        while held:
            stale: dict[str, tuple[CallTool, int, ApprovalRequest]] = {}
            for effect_id, (effect, number, request) in held.items():
                answer = answers.pop(ask_id(effect.effect_id, number))
                decision = _decision(answer)
                verdict = "stale" if decision is None else review(request, decision)
                if verdict == "approved":
                    approved.append(effect)
                elif verdict == "denied" and decision is not None:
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
            answers |= {r.effect_id: r for r in await run_batch(approved, self)}
        merged = answers | results
        return [merged[effect_id] for effect_id in effect_ids]

    def _request(self, effect: CallTool, number: int, reason: str) -> ApprovalRequest:
        """The question for one exact call, bound to its arguments and run scope.

        The interrupt id is `<tool effect path>/ask:<n>`: `<tool effect id>/ask:<n>`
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


def _ask(effect: CallTool, number: int, request: ApprovalRequest) -> AskHuman:
    """The kernel-issued question for a gated call; its effect id is positional."""
    return AskHuman(effect_id=ask_id(effect.effect_id, number), request=request)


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
    validator: ArgsValidator | None = None,
    scope: RunScope,
    events: Events | None = None,
) -> AgentResult:
    """Run one agent's loop at `scope` (its run scope: thread, run id, own path)
    from `start`, the state its brain started with, as the version step saved it.

    `budget` caps the steps of this run and its sub-agents. `AgentResult.steps` is
    what the run charged the run-wide budget: its own steps plus every step its
    sub-agents charged (ADR 0010). `events` receives the UI events the loop
    writes itself (C5); without it, none.
    """
    brain = agent.brain
    gate = _Gate(agent, rt, validator, scope, events or Events(None))
    state = load_state(brain, start)
    steps = used = 0  # own steps (max_steps); steps charged incl. sub-agents (budget)
    while steps < agent.max_steps and used < budget:
        effects = brain.decide(state)
        if len(effects) == 1 and isinstance(effects[0], Done):
            done = effects[0]
            try:
                json.dumps(done.answer, allow_nan=False)
            except (TypeError, ValueError) as exc:
                raise BrainError("Done answer must be JSON") from exc
            # A `Done` with an error: the brain gave up, and the run fails (K2, A3).
            status = "done" if done.error is None else "failed"
            return AgentResult(
                status=status, answer=done.answer, steps=used, error=done.error
            )
        gate.plan(effects, budget - used - 1)  # this step itself costs one
        try:
            results = gate.settle(effects, await gate.run(effects))
        except ModelFailure as exc:
            # The failed step dispatched work, and its joined children's charges
            # are final: both count, or a failed child could overspend its share.
            used += 1 + gate.charged
            return AgentResult(
                status="failed",
                answer=_partial_answer(brain, state),
                steps=used,
                error=str(exc),
            )
        steps += 1
        used += 1 + gate.charged
        state = load_state(brain, brain.fold(state, effects, results))
    reason = (
        "max_steps reached" if steps >= agent.max_steps else "run step budget spent"
    )
    return AgentResult(
        status="stopped",
        answer=_partial_answer(brain, state),
        steps=used,
        error=reason,
    )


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
