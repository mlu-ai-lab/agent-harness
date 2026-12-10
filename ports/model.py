"""The model port over Pydantic AI (P1, P2): the one module that imports pydantic_ai,
and the one that imports anthropic (for the Vertex client).

`PydanticAIModel` converts `Msg` (agents/messages.py) to and from Pydantic AI
messages inside; nothing else sees Pydantic AI types (ADR 0021). `tool_schema`
is the schema `@tool` uses (ADR 0023).
"""

from collections.abc import Callable, Sequence
from typing import Any

from pydantic import JsonValue
from pydantic_ai.messages import ModelMessage
from pydantic_ai.models import Model

from agents.messages import Msg
from kernel.ports import ModelPort, ModelRequest, ModelResult


class PydanticAIModel(ModelPort):
    """`model`, e.g. "anthropic-vertex:claude-sonnet-5-5"; `CallLLM.settings["model"]`,
    when set, picks the model per call. A Pydantic AI `Model` instance stands in for
    a name (tests pass a `FunctionModel`)."""

    def __init__(
        self,
        model: str | Model,
        *,
        fallback: Sequence[str | Model] = (),
        max_concurrency: int | None = None,
        strict: bool = True,
    ):
        self.model, self.fallback = model, tuple(fallback)
        self.max_concurrency, self.strict = max_concurrency, strict

    async def complete(self, request: ModelRequest) -> ModelResult:
        raise NotImplementedError("#44: PydanticAIModel.complete")


def tool_schema(
    fn: Callable[..., Any], *, name: str, description: str
) -> dict[str, JsonValue]:
    """`pydantic_ai.Tool(fn).tool_def`'s parameters schema; a `ToolContext`
    parameter is left out."""
    raise NotImplementedError("#45: tool_schema")


def to_pydantic_ai(messages: Sequence[Msg]) -> list[ModelMessage]:
    """Our transcript as Pydantic AI messages (what `complete` sends)."""
    raise NotImplementedError("#43: to_pydantic_ai")


def from_pydantic_ai(messages: Sequence[ModelMessage]) -> list[Msg]:
    """Pydantic AI messages as our transcript; the inverse of `to_pydantic_ai`."""
    raise NotImplementedError("#43: from_pydantic_ai")
