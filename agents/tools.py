"""Tools as plain Python functions (ADR 0018): `@tool` and the host's one ToolPort.

`@tool` turns a function into a `FunctionTool`: a `ToolSpec` that also carries the
function, so a brain lists it like any spec and the kernel sees only the spec. The
input schema is `pydantic_ai.Tool(fn).tool_def`'s, from the type hints, built in
the model adapter (P2, `ports.model.tool_schema`); the same adapter checks each
call's arguments against it (ADR 0034). The description is the docstring. A
parameter annotated `ToolContext` receives the call's context (its idempotency
key, for a write tool) and is not in the schema.

    @tool(risk="write", approval=True)
    def send(to: str, body: str) -> str:
        "Send an email."

`FunctionTools` is a host's ToolPort: it runs each call with the function its tool
name names, one function per name across every agent. The kernel's allowlist
(invariant 11) keeps each agent to its own tools first.
"""

import inspect
from collections.abc import Callable, Iterable, Mapping
from typing import Any, Literal, overload

from pydantic import JsonValue, PrivateAttr, ValidationError

from agents.toolloop import FINAL_ANSWER
from features.skills import READ_SKILL
from kernel.effects import ToolCall, ToolFailure, ToolSpec
from kernel.ports import ToolContext, ToolPort
from ports.model import tool_args, tool_schema

type Risk = Literal["read", "contained", "write", "irreversible"]
RESERVED = frozenset({FINAL_ANSWER, READ_SKILL.name})  # brains answer these themselves


class FunctionTool(ToolSpec):
    """A ToolSpec with the function that runs it; calling it calls the function."""

    _personal_fields: frozenset[str] | None = PrivateAttr(default=None)
    _source: str | None = PrivateAttr(default=None)

    @property
    def personal_fields(self) -> frozenset[str] | None:
        return self._personal_fields

    @property
    def source(self) -> str | None:
        return self._source

    _fn: Callable[..., Any] = PrivateAttr()
    _args: Callable[[Mapping[str, JsonValue]], dict[str, Any]] = PrivateAttr()
    _context: str | None = PrivateAttr(default=None)  # the ToolContext parameter

    @property
    def fn(self) -> Callable[..., Any]:
        return self._fn

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        return self._fn(*args, **kwargs)

    async def invoke(self, call: ToolCall, ctx: ToolContext) -> JsonValue:
        """Run the function on `call.args`, checked against its schema."""
        try:
            args = self._args(call.args)
        except ValidationError as exc:
            raise ToolFailure("invalid_args", str(exc), nothing_sent=True) from exc
        if self._context:
            args[self._context] = ctx
        result = self._fn(**args)
        return await result if inspect.isawaitable(result) else result


@overload
def tool(fn: Callable[..., Any], /) -> FunctionTool: ...


@overload
def tool(
    *,
    name: str | None = None,
    description: str | None = None,
    risk: Risk = "read",
    approval: bool = False,
    idempotent: bool = False,
    timeout_s: float | None = None,
    max_attempts: int = 1,
    personal_fields: tuple[str, ...] | None = None,
    source: str | None = None,
) -> Callable[[Callable[..., Any]], FunctionTool]: ...


def tool(
    fn: Callable[..., Any] | None = None,
    /,
    *,
    name: str | None = None,
    description: str | None = None,
    risk: Risk = "read",
    approval: bool = False,
    idempotent: bool = False,
    timeout_s: float | None = None,
    max_attempts: int = 1,
    personal_fields: tuple[str, ...] | None = None,
    source: str | None = None,
) -> FunctionTool | Callable[[Callable[..., Any]], FunctionTool]:
    """`@tool`, or `@tool(risk="write", approval=True, ...)`: a FunctionTool.

    `approval` sets `requires_approval`. In real-data mode, `personal_fields`
    declares JSON field names and `source` names a registered data source.
    """

    def build(fn: Callable[..., Any]) -> FunctionTool:
        tool_name = name or getattr(fn, "__name__", "")
        if not tool_name:
            raise ValueError(f"{fn!r} has no name: pass @tool(name=...)")
        if tool_name in RESERVED:
            raise ValueError(f"Tool name {tool_name!r} is reserved")
        text = description or inspect.getdoc(fn)
        if not text:
            raise ValueError(f"Tool {tool_name!r} needs a docstring or description")
        context = None
        for param in inspect.signature(fn, eval_str=True).parameters.values():
            if param.annotation is ToolContext:
                context = param.name
            elif param.annotation is inspect.Parameter.empty or param.kind not in (
                inspect.Parameter.POSITIONAL_OR_KEYWORD,
                inspect.Parameter.KEYWORD_ONLY,
            ):
                raise ValueError(
                    f"Tool {tool_name!r}: {param.name} needs a type and a keyword"
                )
        spec = FunctionTool(
            name=tool_name,
            description=text,
            input_schema=tool_schema(fn, name=tool_name, description=text),
            risk=risk,
            requires_approval=approval,
            idempotent=idempotent,
            timeout_s=timeout_s,
            max_attempts=max_attempts,
        )
        spec._fn, spec._context = fn, context
        spec._args = tool_args(fn, name=tool_name)
        spec._personal_fields = (
            None if personal_fields is None else frozenset(personal_fields)
        )
        spec._source = source
        return spec

    return build(fn) if fn is not None else build


class FunctionTools(ToolPort):
    """A host's ToolPort: each call runs the function its tool name names."""

    def __init__(self, tools: Iterable[FunctionTool]):
        self.tools: dict[str, FunctionTool] = {}
        for spec in tools:
            known = self.tools.setdefault(spec.name, spec)
            if (
                known.fn is not spec.fn
                or known.personal_fields != spec.personal_fields
                or known.source != spec.source
            ):
                raise ValueError(f"Two functions are named tool {spec.name!r}")

    async def run(self, call: ToolCall, ctx: ToolContext) -> JsonValue:
        spec = self.tools.get(call.name)
        if spec is None:  # the kernel's allowlist stops these first (invariant 11)
            raise ToolFailure("permanent", f"No function for tool {call.name!r}")
        return await spec.invoke(call, ctx)
