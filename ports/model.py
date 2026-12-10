"""The model port over Pydantic AI (P1, P2): the one module that imports pydantic_ai,
and the one that imports anthropic (for the Vertex client).

`PydanticAIModel` converts `Msg` (agents/messages.py) to and from Pydantic AI
messages inside; nothing else sees Pydantic AI types (ADR 0021). `tool_schema`
is the schema `@tool` uses (ADR 0023), and `tool_args` checks a call against it
(ADR 0034).
"""

import inspect
from collections.abc import Callable, Mapping, Sequence
from typing import Any, cast

from pydantic import JsonValue
from pydantic_ai import Tool
from pydantic_ai.messages import ModelMessage
from pydantic_ai.models import Model

from agents.messages import Msg
from kernel.ports import ModelPort, ModelRequest, ModelResult, ToolContext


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
    schema = _tool(fn, name, description).tool_def.parameters_json_schema
    return cast(dict[str, JsonValue], schema)


def tool_args(
    fn: Callable[..., Any], *, name: str
) -> Callable[[Mapping[str, JsonValue]], dict[str, Any]]:
    """Checks a call's arguments against `tool_schema`'s schema and returns `fn`'s
    keyword arguments, defaults filled and a `ToolContext` parameter left out.
    Raises pydantic's `ValidationError`."""
    return _tool(fn, name, None).function_schema.validator.validate_python


def _tool(fn: Callable[..., Any], name: str, description: str | None) -> Tool:
    """`fn` as a Pydantic AI tool, seen without its `ToolContext` parameter (Pydantic
    AI knows only its own `RunContext`)."""
    signature = inspect.signature(fn, eval_str=True)
    kept = [p for p in signature.parameters.values() if p.annotation is not ToolContext]

    def shown(*args: Any, **kwargs: Any) -> Any:
        return fn(*args, **kwargs)

    shown.__name__ = shown.__qualname__ = getattr(fn, "__name__", name)
    shown.__module__, shown.__doc__ = getattr(fn, "__module__", __name__), fn.__doc__
    shown.__signature__ = signature.replace(parameters=kept)  # ty: ignore[missing-attribute]
    shown.__annotations__ = {p.name: p.annotation for p in kept}
    if signature.return_annotation is not signature.empty:
        shown.__annotations__["return"] = signature.return_annotation
    return Tool(shown, name=name, description=description)


def to_pydantic_ai(messages: Sequence[Msg]) -> list[ModelMessage]:
    """Our transcript as Pydantic AI messages (what `complete` sends)."""
    raise NotImplementedError("#43: to_pydantic_ai")


def from_pydantic_ai(messages: Sequence[ModelMessage]) -> list[Msg]:
    """Pydantic AI messages as our transcript; the inverse of `to_pydantic_ai`."""
    raise NotImplementedError("#43: from_pydantic_ai")
