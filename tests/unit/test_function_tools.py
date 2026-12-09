"""Ticket #33: `@tool` functions are ToolSpecs, and FunctionTools is their ToolPort."""

import pytest

from agents.tools import FunctionTool, FunctionTools, tool
from kernel.effects import ToolCall, ToolFailure, ToolSpec
from kernel.ids import RunScope
from kernel.ports import ToolContext


@tool
def add(a: int, b: int = 2) -> int:
    """Add two numbers."""
    return a + b


@tool(name="stamp", risk="write", approval=True, idempotent=True, max_attempts=2)
async def stamped(text: str, ctx: ToolContext) -> str:
    """Stamp a text with the call's idempotency key."""
    return f"{text}:{ctx.idempotency_key}"


def context(spec: ToolSpec) -> ToolContext:
    scope = RunScope(thread_id="t", run_id="r", path=("tool:0.0",))
    return ToolContext(scope=scope, idempotency_key="k", attempt=1, spec=spec)


def test_schema_from_type_hints_and_description_from_docstring():
    assert isinstance(add, ToolSpec) and add.name == "add"
    assert add.description == "Add two numbers."
    assert add.input_schema == {
        "type": "object",
        "properties": {
            "a": {"type": "integer", "title": "A"},
            "b": {"type": "integer", "title": "B", "default": 2},
        },
        "required": ["a"],
        "additionalProperties": False,
    }
    assert (add.risk, add.requires_approval, add.idempotent) == ("read", False, False)
    assert add(1, 2) == 3  # still the function


def test_flags_and_a_context_parameter_outside_the_schema():
    assert stamped.name == "stamp"
    assert (stamped.risk, stamped.requires_approval, stamped.idempotent) == (
        "write",
        True,
        True,
    )
    assert stamped.max_attempts == 2
    assert list(stamped.input_schema["properties"]) == ["text"]


@pytest.mark.parametrize("name", ["final_answer", "read_skill"])
def test_reserved_tool_names_raise(name):
    def reserved(a: int) -> int:
        """Shadows a brain's own tool."""
        return a

    with pytest.raises(ValueError, match=name):
        tool(name=name)(reserved)
    reserved.__name__ = name
    with pytest.raises(ValueError, match=name):
        tool(reserved)


def test_a_tool_needs_a_docstring_and_typed_parameters():
    def undocumented(a: int) -> int:
        return a

    def untyped(a) -> int:
        return a

    with pytest.raises(ValueError, match="docstring"):
        tool(undocumented)
    with pytest.raises(ValueError, match="type"):
        tool(description="d")(untyped)


async def test_function_tools_run_each_call_by_name():
    port = FunctionTools([add, stamped])
    assert (
        await port.run(ToolCall(id="c", name="add", args={"a": 1}), context(add)) == 3
    )
    call = ToolCall(id="c", name="stamp", args={"text": "hi"})
    assert await port.run(call, context(stamped)) == "hi:k"
    with pytest.raises(ToolFailure) as invalid:
        await port.run(ToolCall(id="c", name="add", args={"a": "x"}), context(add))
    assert invalid.value.kind == "invalid_args" and invalid.value.nothing_sent
    with pytest.raises(ToolFailure) as unknown:
        await port.run(ToolCall(id="c", name="nope", args={}), context(add))
    assert unknown.value.kind == "permanent"


def test_one_function_per_tool_name():
    @tool(name="add")
    def other(a: int) -> int:
        """Another add."""
        return a

    assert isinstance(other, FunctionTool)
    FunctionTools([add, add])  # the same function twice is one binding
    with pytest.raises(ValueError, match="add"):
        FunctionTools([add, other])
