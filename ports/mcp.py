"""MCP tools (P3, ADR 0048): the one module that imports mcp.

Every MCP tool is a non-idempotent `write` unless its `MCPToolConfig` says
otherwise; server annotations never change a `ToolSpec` (invariant 12). Each
run pins its servers' tool lists in its pin step and connects with secrets
resolved for its own run context.
"""

from collections.abc import Sequence
from typing import Literal

from pydantic import BaseModel, Field, JsonValue

from kernel.context import CredentialResolver, RunContext
from kernel.effects import ToolCall, ToolSpec
from kernel.ports import ToolContext, ToolPort


class MCPToolConfig(BaseModel):
    risk: Literal["read", "write", "irreversible"] = "write"
    idempotent: bool = False
    approval: bool = False


class MCPServer(BaseModel):
    name: str
    transport: Literal["stdio", "streamable_http"]
    command: list[str] = Field(default_factory=list)  # stdio
    url: str | None = None  # streamable_http
    # HTTP header or stdio environment variable -> secret name, resolved per run
    credentials: dict[str, str] = Field(default_factory=dict)
    # an unlisted tool gets MCPToolConfig()'s defaults
    tools: dict[str, MCPToolConfig] = Field(default_factory=dict)


class MCPTools(ToolPort):
    """Calls the servers' tools; the pin step pins each server's tool list.

    Connections are per run and take their secrets from `credentials` for the
    run's context, inside the step (K6). A result is a list of message parts as
    JSON (ADR 0053).
    """

    def __init__(self, servers: Sequence[MCPServer], credentials: CredentialResolver):
        raise NotImplementedError("#102: MCPTools")

    async def pin(self, server: str, context: RunContext) -> list[ToolSpec]:
        """`server`'s tools now, its config applied: what `Pins.mcp` holds."""
        raise NotImplementedError("#102: MCPTools.pin")

    async def run(self, call: ToolCall, ctx: ToolContext) -> JsonValue:
        raise NotImplementedError("#102: MCPTools.run")
