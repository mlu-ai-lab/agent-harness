import json
from collections import Counter
from collections.abc import Awaitable, Sequence
from dataclasses import dataclass

from pydantic import BaseModel, JsonValue

from kernel.batch import BrainError, StateNotSerialisable, run_batch
from kernel.brain import Brain, Pins
from kernel.effects import (
    AgentResult,
    AskHuman,
    CallLLM,
    CallTool,
    Done,
    Effect,
    EffectResult,
    ErrorKind,
    ModelFailure,
    RunAgent,
)
from kernel.ids import child_path
from kernel.pipeline import (
    Block,
    CheckContext,
    Extension,
    NeedsApproval,
    Stage,
    compose,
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


def make_agent(
    brain: Brain, *, max_steps: int = 50, extensions: Sequence[Extension] = ()
) -> Agent:
    capabilities = {
        capability for extension in extensions for capability in extension.provides
    }
    for tool in brain.tools:
        if tool.risk != "read" and "ledger" not in capabilities:
            raise FailClosed(f"Tool {tool.name!r} requires a ledger")
        if tool.requires_approval and "approvals" not in capabilities:
            raise FailClosed(f"Tool {tool.name!r} requires approvals")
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
        writes = any(tool.risk != "read" for tool in agent.brain.tools)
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


def _state(brain: Brain, state: BaseModel) -> BaseModel:
    try:
        data = json.loads(json.dumps(state.model_dump(mode="json"), allow_nan=False))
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
    """

    def __init__(
        self,
        agent: Agent,
        rt: Runtime,
        validator: ArgsValidator | None,
        path: tuple[str, ...],
    ):
        self.configured, self.rt, self.validator, self.path = agent, rt, validator, path
        self.specs = {tool.name: tool for tool in agent.brain.tools}
        self.extensions = compose(list(agent.extensions))
        self.allowlist = compose(
            [e for e in agent.extensions if e.stage == Stage.ALLOWLIST]
        )
        self.policy = compose(
            [e for e in agent.extensions if e.stage != Stage.ALLOWLIST]
        )
        self.calls: Counter[str] = Counter()  # dispatched calls per tool this run
        self.strikes: Counter[str] = Counter()  # invalid_args results per tool
        self.delegates = frozenset(agent.brain.delegates.values())
        self.shares: dict[str, int] = {}  # this batch's budget share per delegation
        self.charged = 0  # steps this batch's children used, summed as they finish

    def llm(self, effect: CallLLM) -> Awaitable[ModelResult]:
        view = self.extensions.model_view(effect.messages)
        return self.rt.llm(effect.model_copy(update={"messages": view}))

    def tool(self, effect: CallTool) -> Awaitable[EffectResult]:
        rejected = self._screen(effect)
        if rejected is not None:
            return _ready(rejected)
        self.calls[effect.call.name] += 1
        return self.rt.tool(effect)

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
            return _ready(
                EffectResult(
                    effect_id=effect.effect_id,
                    error_kind="invalid_args",
                    error=f"{effect.agent!r} is not a delegate of"
                    f" {self.configured.brain.name!r}",
                )
            )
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

    def _screen(self, effect: CallTool) -> EffectResult | None:
        """Allowlist → validate → guardrails and checks; a result here means rejected."""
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
            path=child_path(self.path, effect.effect_id),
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
        verdict = most_restrictive([allowed, self.policy.check(effect, ctx)])
        if isinstance(verdict, Block):
            return reject("permanent", verdict.reason)
        if isinstance(verdict, NeedsApproval):
            raise NotImplementedError("Kernel-issued approvals belong to ticket #5")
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


async def run_agent(
    agent: Agent,
    task: str,
    pins: Pins,
    rt: Runtime,
    *,
    budget: int,
    validator: ArgsValidator | None = None,
    path: tuple[str, ...] = (),
) -> AgentResult:
    """Run one agent's loop. `budget` caps the steps of this run and its sub-agents.

    `AgentResult.steps` is what the run charged the run-wide budget: its own steps
    plus every step its sub-agents charged (ADR 0010).
    """
    brain = agent.brain
    gate = _Gate(agent, rt, validator, path)
    state = _state(brain, brain.start(task, pins))
    steps = used = 0  # own steps (max_steps); steps charged incl. sub-agents (budget)
    while steps < agent.max_steps and used < budget:
        effects = brain.decide(state)
        if len(effects) == 1 and isinstance(effects[0], Done):
            try:
                json.dumps(effects[0].answer, allow_nan=False)
            except (TypeError, ValueError) as exc:
                raise BrainError("Done answer must be JSON") from exc
            return AgentResult(status="done", answer=effects[0].answer, steps=used)
        gate.plan(effects, budget - used - 1)  # this step itself costs one
        try:
            results = gate.settle(effects, await run_batch(effects, gate))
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
        state = _state(brain, brain.fold(state, effects, results))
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
