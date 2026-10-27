from collections.abc import Callable, Mapping, Sequence
from typing import Protocol, TypeVar

from pydantic import BaseModel, Field

from kernel.effects import Effect, EffectResult, ToolSpec


class SkillPin(BaseModel):
    name: str
    description: str
    version: str
    trusted: bool
    files: dict[str, str]


class Pins(BaseModel):
    skills: dict[str, SkillPin] = Field(default_factory=dict)


S = TypeVar("S", bound=BaseModel)


class Brain(Protocol[S]):
    name: str
    State: type[S]
    tools: Sequence[ToolSpec]
    skills: Sequence[str]
    delegates: Mapping[str, str]
    upgrades: Mapping[int, Callable[[dict], dict]]

    def start(self, task: str, pins: Pins) -> S:
        raise NotImplementedError

    def decide(self, state: S) -> list[Effect]:
        raise NotImplementedError

    def fold(self, state: S, effects: list[Effect], results: list[EffectResult]) -> S:
        raise NotImplementedError
