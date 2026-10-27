from collections.abc import Sequence
from dataclasses import dataclass

from kernel.brain import Brain
from kernel.pipeline import Extension


class FailClosed(Exception):
    pass


class DelegationError(Exception):
    pass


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
    raise NotImplementedError


def build_registry(agents: Sequence[Agent], *, run_step_budget: int = 500) -> Registry:
    raise NotImplementedError
