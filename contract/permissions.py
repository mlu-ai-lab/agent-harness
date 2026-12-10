from collections.abc import Sequence

from kernel.agent import FailClosed
from kernel.effects import CallTool, ToolSpec
from kernel.pipeline import Allow, Block, CheckContext, Stage


class PermissionsExtension:
    """One agent's tool allowlist and per-run call limits (C4).

    Provider-native tools bypass the pipeline, so only read-only ones may be
    allowlisted; the model port reads `native_tools` to switch them on. `servers`
    allowlists the tools a run pinned from those MCP servers (P3).
    """

    stage = Stage.ALLOWLIST
    provides = frozenset({"permissions"})

    def __init__(
        self,
        tools: Sequence[ToolSpec],
        *,
        limits: dict[str, int] | None = None,
        native_tools: Sequence[ToolSpec] = (),
        servers: Sequence[str] = (),
    ):
        side_effecting = [tool.name for tool in native_tools if tool.risk != "read"]
        if side_effecting:
            raise FailClosed(
                f"Provider-native tools must be read-only: {side_effecting}"
            )
        self.allowed = frozenset(tool.name for tool in tools)
        self.limits = dict(limits or {})
        self.native_tools = tuple(native_tools)
        self.servers = frozenset(servers)

    def check(self, call: CallTool, ctx: CheckContext) -> Allow | Block:
        name = call.call.name
        if name not in self.allowed and ctx.mcp_server not in self.servers:
            return Block(reason=f"Tool {name!r} is not allowlisted for {ctx.agent!r}")
        limit = self.limits.get(name)
        if limit is not None and ctx.call_counts.get(name, 0) >= limit:
            return Block(
                reason=f"Tool {name!r} reached its limit of {limit} calls this run"
            )
        return Allow()
