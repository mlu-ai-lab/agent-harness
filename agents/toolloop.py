from collections.abc import Mapping, Sequence
from typing import Literal

from pydantic import BaseModel, Field, JsonValue

from kernel.brain import Brain, Pins
from kernel.effects import Effect, EffectResult, ToolCall, ToolSpec

FINAL_ANSWER = "final_answer"


class Msg(BaseModel):
    role: Literal["system", "user", "assistant", "tool"]
    content: str = ""
    tool_calls: list[ToolCall] = Field(default_factory=list)
    tool_call_id: str | None = None
    provider_raw: JsonValue = None


class ToolLoopBrain(Brain):
    def __init__(
        self,
        name: str,
        prompt: str,
        tools: Sequence[ToolSpec],
        *,
        skills: Sequence[str] = (),
        delegates: Mapping[str, str] | None = None,
    ):
        raise NotImplementedError

    def start(self, task: str, pins: Pins) -> BaseModel:
        raise NotImplementedError

    def decide(self, state: BaseModel) -> list[Effect]:
        raise NotImplementedError

    def fold(
        self, state: BaseModel, effects: list[Effect], results: list[EffectResult]
    ) -> BaseModel:
        raise NotImplementedError


def delegate_spec(name: str, description: str) -> ToolSpec:
    raise NotImplementedError
