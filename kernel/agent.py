from collections.abc import Sequence
from dataclasses import dataclass

import json
from pydantic import BaseModel
from kernel.batch import BrainError, StateNotSerialisable, run_batch
from kernel.brain import Brain, Pins
from kernel.effects import AgentResult, Done, ModelFailure
from kernel.ports import Runtime
from kernel.pipeline import Extension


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
    capabilities = {capability for extension in extensions for capability in extension.provides}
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
        if type(version) is not int or type(target) is not int or not 1 <= version <= target:
            raise ValueError("State must have a supported integer version")
        while version < target:
            data = brain.upgrades[version](data)
            version += 1
            if data["v"] != version:
                raise ValueError("State upgrade must advance exactly one version")
        return brain.State.model_validate_json(json.dumps(data, allow_nan=False))
    except (AttributeError, KeyError, TypeError, ValueError) as exc:
        raise StateNotSerialisable(f"Invalid brain state: {exc}") from exc


async def run_agent(agent: Agent, task: str, pins: Pins, rt: Runtime, *, budget: int) -> AgentResult:
    brain = agent.brain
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
            results = await run_batch(effects, rt)
        except ModelFailure as exc:
            return AgentResult(status="failed", answer=None, steps=steps, error=str(exc))
        steps += 1
        state = _state(brain, brain.fold(state, effects, results))
    return AgentResult(status="stopped", answer=None, steps=steps)
