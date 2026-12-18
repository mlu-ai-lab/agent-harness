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


class MemoryPin(BaseModel):
    """An agent's memory at run start (F3, ADR 0142): the scope its run reads and
    writes, and for a built-in provider what that scope held, key -> text. None
    for an external provider, whose reads are saved steps instead (invariant 10)."""

    scope: str
    memories: dict[str, str] | None = None


class Pins(BaseModel):
    skills: dict[str, SkillPin] = Field(default_factory=dict)
    # MCP server -> its tools at run start, config applied (P3, C3)
    mcp: dict[str, list[ToolSpec]] = Field(default_factory=dict)
    # The agent's memory at run start, when it has the memory block (F3)
    memory: MemoryPin | None = None


S = TypeVar("S", bound=BaseModel)


class Brain(Protocol[S]):
    name: str
    State: type[S]
    tools: Sequence[ToolSpec]
    skills: Sequence[str]
    delegates: Mapping[str, str]
    upgrades: Mapping[int, Callable[[dict], dict]]
    # Optional, like `prompt_hash`: the MCP servers this brain uses, by name (P3).
    # Read with servers(brain).
    # Optional: `continue_thread(previous, task, pins) -> S`, pure (invariant 2).
    # A root agent's run on a thread whose last finished run ended done with the
    # same agent starts from it instead of `start`: `previous` is that run's
    # final state, lifted to this version (ADR 0095). Without it, every run
    # starts fresh.

    def start(self, task: str, pins: Pins) -> S:
        raise NotImplementedError

    def decide(self, state: S) -> list[Effect]:
        raise NotImplementedError

    def fold(self, state: S, effects: list[Effect], results: list[EffectResult]) -> S:
        raise NotImplementedError


def servers(brain: Brain) -> tuple[str, ...]:
    """The MCP servers `brain` names (P3): its optional `mcp`, or none."""
    return tuple(getattr(brain, "mcp", ()))
