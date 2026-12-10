from collections.abc import Sequence
from typing import Protocol

from kernel.brain import Pins
from kernel.context import RunContext
from kernel.effects import ToolSpec
from kernel.ids import RunScope


class PinStore(Protocol):
    def get(self, scope: RunScope) -> Pins | None:
        raise NotImplementedError

    def put(self, scope: RunScope, pins: Pins) -> None:
        raise NotImplementedError


class SkillCatalogue(Protocol):
    def snapshot(self, names: Sequence[str]) -> Pins:
        raise NotImplementedError

    def attach(self, store: PinStore) -> None:
        """Pinned reads (read_skill) resolve a run's pin through this store."""
        raise NotImplementedError


class MCPToolCatalogue(Protocol):
    """MCP servers' tool lists now (`ports.mcp.MCPTools`)."""

    async def pin(self, server: str, context: RunContext) -> list[ToolSpec]:
        raise NotImplementedError


class Pinner:
    """The runtime's pin step (C3): one pin per run scope, taken once, then reused.

    `library` serves the skills and `mcp` the MCP tool lists (P3); either may be
    missing when no agent needs it."""

    def __init__(
        self,
        library: SkillCatalogue | None,
        store: PinStore,
        *,
        mcp: MCPToolCatalogue | None = None,
    ):
        self.library, self.store = library, store
        self.mcp = mcp
        if library is not None:
            library.attach(store)

    def pin(self, scope: RunScope, skills: Sequence[str]) -> Pins:
        pinned = self.store.get(scope)
        if pinned is not None:
            return pinned
        return self._save(scope, self._skills(scope, skills))

    async def capture(
        self,
        scope: RunScope,
        skills: Sequence[str],
        servers: Sequence[str],
        context: RunContext,
    ) -> Pins:
        """`pin`, plus each MCP server's tool list, listed with the run's
        credentials (P3); a resumed step reads the stored pin and lists nothing."""
        pinned = self.store.get(scope)
        if pinned is not None:
            return pinned
        pins = self._skills(scope, skills)
        pins.mcp = await self._list_tools(scope, servers, context)
        return self._save(scope, pins)

    def _skills(self, scope: RunScope, skills: Sequence[str]) -> Pins:
        if self.library is not None:
            return self.library.snapshot(skills)
        if skills:
            raise ValueError("Pinning skills requires a skill library")
        return Pins()

    async def _list_tools(
        self, scope: RunScope, servers: Sequence[str], context: RunContext
    ) -> dict[str, list[ToolSpec]]:
        if self.mcp is None:
            raise ValueError("Pinning MCP tools requires an MCP catalogue")
        return {server: await self.mcp.pin(server, context) for server in servers}

    def _save(self, scope: RunScope, pins: Pins) -> Pins:
        self.store.put(scope, pins)
        return self.store.get(scope) or pins  # a racing writer's pin wins
