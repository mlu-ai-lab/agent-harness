import json
from collections import Counter
from collections.abc import Awaitable, Sequence
from dataclasses import dataclass

from pydantic import BaseModel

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
    raise NotImplementedError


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

    def llm(self, effect: CallLLM) -> Awaitable[ModelResult]:
        view = self.extensions.model_view(effect.messages)
        return self.rt.llm(effect.model_copy(update={"messages": view}))

    def tool(self, effect: CallTool) -> Awaitable[EffectResult]:
        rejected = self._screen(effect)
        if rejected is not None:
            return _ready(rejected)
        self.calls[effect.call.name] += 1
        return self.rt.tool(effect)

    def agent(self, effect: RunAgent) -> Awaitable[EffectResult]:
        return self.rt.agent(effect)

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
    brain = agent.brain
    gate = _Gate(agent, rt, validator, path)
    state = _state(brain, brain.start(task, pins))
    steps = 0
    while steps < min(agent.max_steps, budget):
        effects = brain.decide(state)
        if len(effects) == 1 and isinstance(effects[0], Done):
            try:
                json.dumps(effects[0].answer, allow_nan=False)
            except (TypeError, ValueError) as exc:
                raise BrainError("Done answer must be JSON") from exc
            return AgentResult(status="done", answer=effects[0].answer, steps=steps)
        try:
            results = gate.settle(effects, await run_batch(effects, gate))
        except ModelFailure as exc:
            return AgentResult(
                status="failed", answer=None, steps=steps, error=str(exc)
            )
        steps += 1
        state = _state(brain, brain.fold(state, effects, results))
    return AgentResult(status="stopped", answer=None, steps=steps)
