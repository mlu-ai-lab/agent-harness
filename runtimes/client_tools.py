"""Tool-stage routing for a client-owned effect."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from pydantic import JsonValue

from contract.client_tools import ClientTool
from kernel.effects import ToolCall
from kernel.pipeline import Stage
from kernel.ports import ToolContext, ToolPort


@dataclass
class ClientTools:
    wait: Callable[[ToolCall, ToolContext, ClientTool], Awaitable[JsonValue]]
    stage = Stage.TOOL
    provides = frozenset()

    def wrap_tools(self, tools: ToolPort) -> ToolPort:
        return _ClientTools(tools, self.wait)


@dataclass
class _ClientTools:
    tools: ToolPort
    wait: Callable[[ToolCall, ToolContext, ClientTool], Awaitable[JsonValue]]

    async def run(self, call: ToolCall, ctx: ToolContext) -> JsonValue:
        if isinstance(ctx.spec, ClientTool):
            return await self.wait(call, ctx, ctx.spec)
        return await self.tools.run(call, ctx)
