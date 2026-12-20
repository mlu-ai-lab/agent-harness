"""The run's pinned frontend tools and internal client-call pause."""

from copy import copy
from dataclasses import replace
from typing import Any, cast

from pydantic import JsonValue, TypeAdapter

from contract.permissions import PermissionsExtension
from contract.run_input import RunTask
from kernel.agent import Agent
from kernel.effects import Question, ToolCall, ToolSpec


def client_tool_mutates(name: str) -> bool:
    """Only the supported read operations may run without a reservation."""
    return name not in {"snapshot", "query"}


class ClientTool(ToolSpec):
    wait_s: float


class ClientCall(Question):
    """A tool step waiting for an app, carried by the host's pause machinery."""

    client_call: ToolCall
    deadline: float
    mutating: bool

    def fact(self) -> dict[str, JsonValue]:
        return {"path": list(self.scope.path), "call_id": self.client_call.id}


_SPECS = TypeAdapter(list[ClientTool])


def with_client_tools(
    task: RunTask, tools: list[ClientTool], starter: str | None
) -> RunTask:
    if not tools:
        return task
    return {
        "client_tools": _SPECS.dump_python(tools, mode="json"),
        "task": task,
        "client_starter": starter,
    }


def client_tools(task: RunTask) -> list[ClientTool]:
    if isinstance(task, dict) and "client_tools" in task:
        return _SPECS.validate_python(task["client_tools"])
    return []


def bind_client_tools(agent: Agent, task: RunTask) -> Agent:
    """Bind per-run tools without changing the shared registry or brain."""
    specs = client_tools(task)
    if not specs:
        return agent
    brain = copy(agent.brain)
    model_tools = getattr(brain, "model_tools", None)
    extra = () if model_tools is None else model_tools[len(brain.tools) :]
    brain.tools = (*brain.tools, *specs)
    if model_tools is not None:
        cast(Any, brain).model_tools = [*brain.tools, *extra]
    extensions = []
    for extension in agent.extensions:
        if isinstance(extension, PermissionsExtension):
            extension = copy(extension)
            extension.allowed |= {spec.name for spec in specs}
        extensions.append(extension)
    return replace(agent, brain=brain, extensions=extensions)
