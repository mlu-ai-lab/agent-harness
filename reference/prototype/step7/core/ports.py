"""Interfaces. Imports no agent framework."""
from typing import Any, Awaitable, Callable, Protocol

from step7.core.types import AskHuman, CallLLM, CallTool, Effect, EffectResult, ModelRequest, ModelResult, RunAgent, ToolCall


class ModelPort(Protocol):
    async def complete(self, request: ModelRequest) -> ModelResult: ...


class ToolPort(Protocol):
    async def run(self, call: ToolCall, idempotency_key: str) -> str: ...


class Runtime(Protocol):
    """How a host carries out effects durably. One per framework, shared by every agent.

    llm/tool/agent must REGISTER the call synchronously when invoked and return an awaitable:
    the core starts a batch's calls in list order, which keeps call order deterministic for
    replay-based engines. agent() must run the child in its own durable namespace.
    """
    def llm(self, effect: CallLLM) -> Awaitable[ModelResult]: ...
    def tool(self, effect: CallTool) -> Awaitable[EffectResult]: ...
    def agent(self, effect: RunAgent) -> Awaitable[EffectResult]: ...
    def ask(self, effect: AskHuman) -> Any: ...                      # may pause the run
    def is_control_flow(self, exc: BaseException) -> bool: ...        # e.g. a pause signal


class Brain(Protocol):
    """One per agent. All pure: no I/O, no clock, no randomness."""
    def start(self, task: str) -> dict: ...
    def decide(self, state: dict) -> list[Effect]: ...
    def fold(self, state: dict, effects: list[Effect], results: list[EffectResult]) -> dict: ...


AgentFn = Callable[[str, Runtime], Awaitable[str]]
