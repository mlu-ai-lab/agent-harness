from collections.abc import Awaitable, Mapping
from typing import Protocol

from pydantic import BaseModel, Field, JsonValue

from kernel.effects import (
    AgentResult,
    ApprovalRequest,
    AskHuman,
    CallLLM,
    CallTool,
    Decision,
    EffectResult,
    RunAgent,
    ToolCall,
    ToolSpec,
)
from kernel.ids import RunScope


class ModelRequest(BaseModel):
    path: tuple[str, ...]
    messages: list[JsonValue]
    tools: list[ToolSpec] = Field(default_factory=list)
    settings: dict[str, JsonValue] = Field(default_factory=dict)


class ModelResult(BaseModel):
    message: JsonValue
    finish_reason: str | None = None
    usage: dict[str, int] = Field(default_factory=dict)
    response_id: str | None = None


class ToolContext(BaseModel):
    scope: RunScope
    idempotency_key: str
    attempt: int
    spec: ToolSpec


class Finished(BaseModel):
    run_id: str
    result: AgentResult


class Paused(BaseModel):
    run_id: str
    segment: int
    requests: list[ApprovalRequest]


type RunStatus = Finished | Paused


class ModelPort(Protocol):
    async def complete(self, request: ModelRequest) -> ModelResult:
        raise NotImplementedError


class ToolPort(Protocol):
    async def run(self, call: ToolCall, ctx: ToolContext) -> JsonValue:
        raise NotImplementedError


class HumanPort(Protocol):
    async def ask(self, requests: list[ApprovalRequest]) -> dict[str, Decision]:
        raise NotImplementedError


class ArgsValidator(Protocol):
    def validate(
        self, schema: dict[str, JsonValue], args: dict[str, JsonValue]
    ) -> list[str]:
        raise NotImplementedError


class EventSink(Protocol):
    def emit(self, scope: RunScope, key: str, event: dict[str, JsonValue]) -> None:
        raise NotImplementedError


class Runtime(Protocol):
    def llm(self, effect: CallLLM) -> Awaitable[ModelResult]:
        raise NotImplementedError

    def tool(self, effect: CallTool) -> Awaitable[EffectResult]:
        raise NotImplementedError

    def agent(self, effect: RunAgent) -> Awaitable[EffectResult]:
        raise NotImplementedError

    def ask(self, effects: list[AskHuman]) -> Awaitable[list[EffectResult]]:
        raise NotImplementedError

    def is_control_flow(self, exc: BaseException) -> bool:
        raise NotImplementedError


class Host(Protocol):
    async def start(self, thread_id: str, agent: str, task: str) -> RunStatus:
        raise NotImplementedError

    async def resume(
        self, thread_id: str, answers: Mapping[str, Decision]
    ) -> RunStatus:
        raise NotImplementedError
