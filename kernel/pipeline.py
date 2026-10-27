from enum import IntEnum
from typing import Protocol

from pydantic import BaseModel, JsonValue

from kernel.effects import CallTool, ToolSpec
from kernel.ports import ModelPort, ToolPort


class Stage(IntEnum):
    ALLOWLIST = 0
    VALIDATE = 1
    GUARDRAILS = 2
    APPROVAL = 3
    LEDGER = 4
    TOOL = 5
    REDACT = 6
    EVENTS = 7


class CheckContext(BaseModel):
    spec: ToolSpec
    agent: str
    path: tuple[str, ...]
    call_counts: dict[str, int]


class Allow(BaseModel):
    pass


class Block(BaseModel):
    reason: str


class NeedsApproval(BaseModel):
    reason: str


class Extension(Protocol):
    stage: Stage
    provides: frozenset[str]

    def wrap_tools(self, tools: ToolPort) -> ToolPort:
        raise NotImplementedError

    def wrap_model(self, model: ModelPort) -> ModelPort:
        raise NotImplementedError

    def model_view(self, messages: list[JsonValue]) -> list[JsonValue]:
        raise NotImplementedError

    def check(self, call: CallTool, ctx: CheckContext) -> Allow | Block | NeedsApproval:
        raise NotImplementedError


def compose(extensions: list[Extension]) -> Extension:
    raise NotImplementedError
