import json
import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, JsonValue

from kernel.batch import BrainError, StateNotSerialisable, check_batch
from kernel.brain import Brain, servers
from kernel.context import RunContext
from kernel.control import CANCELLED as CANCELLED
from kernel.control import TIMEOUT as TIMEOUT
from kernel.control import Boundary, timeout
from kernel.effects import (
    AgentResult,
    AskHuman,
    CallLLM,
    CallTool,
    Done,
    Effect,
    EffectResult,
    ModelFailure,
    RunAgent,
    ToolSpec,
    Usage,
)
from kernel.gate import FailClosed as FailClosed
from kernel.gate import _Gate
from kernel.ids import RunScope
from kernel.pipeline import Extension
from kernel.ports import COST_SPENT as COST_SPENT
from kernel.ports import (
    SPEND_STOP,
    AddUsage,
    ArgsValidator,
    ChargedFailure,
    GateEvents,
    ModelResult,
    Runtime,
)
from kernel.subagents import left, spend


class DelegationError(Exception):
    pass


@dataclass
class Agent:
    brain: Brain
    max_steps: int
    extensions: Sequence[Extension]
    max_cost_usd: Decimal | None = None  # this agent's own cost cap (K11)
    timeout_s: float | None = None
    pinned_tools: tuple[ToolSpec, ...] = ()
    mcp_servers: Mapping[str, str] = field(default_factory=dict)

    @property
    def tools(self) -> list[ToolSpec]:
        return [*self.brain.tools, *self.pinned_tools]


@dataclass
class Registry:
    agents: dict[str, Agent]
    run_step_budget: int


def validate_pinned_tools(agent: Agent, pinned: Sequence[ToolSpec]) -> None:
    """Apply invariant 9 and reserve the brain's names before admitting pinned tools."""
    used = reserved_names(agent.brain)
    for tool in pinned:
        if tool.name in used:
            raise FailClosed(
                f"{agent.brain.name!r}: tool name {tool.name!r} used twice"
            )
        used.add(tool.name)
    have = {c for extension in agent.extensions for c in extension.provides}
    missing = required_capabilities(pinned) - have
    if missing:
        raise FailClosed(
            f"{agent.brain.name!r}: pinned MCP tools require {sorted(missing)}"
        )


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
    tally: AddUsage | None = None,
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
