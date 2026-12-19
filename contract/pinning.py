from collections.abc import Awaitable, Callable, Iterable, Sequence
from dataclasses import replace
from typing import Protocol, runtime_checkable

from kernel.agent import Agent, FailClosed, Registry, validate_pinned_tools
from kernel.brain import MemoryPin, Pins, servers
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


@runtime_checkable
class MemoryIndex(Protocol):
    """An extension whose memory the agent's pin step snapshots (F3, ADR 0142):
    `features.memory.MemoryExtension`."""

    async def pin_memory(self, context: RunContext, agent: str) -> MemoryPin:
        """The scope `agent`'s run reads and writes, and what a built-in
        provider's scope holds now. Raises FailClosed for a scope missing ids."""
        raise NotImplementedError

    def bound(self, store: PinStore) -> MemoryIndex:
        """A copy whose pinned reads (recall) resolve a run's pin through
        `store`, the host's; the block itself is never changed, so one Agent can
        serve two hosts (a harness and its replay)."""
        raise NotImplementedError


def memory_index(extensions: Iterable[object]) -> MemoryIndex | None:
    """The agent's memory block, if it has one."""
    return next((e for e in extensions if isinstance(e, MemoryIndex)), None)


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
        *,
        memory: Callable[[], Awaitable[MemoryPin]] | None = None,
    ) -> Pins:
        """`pin`, plus each MCP server's tool list, listed with the run's
        credentials (P3), and `memory()`, the agent's memory now (F3); a resumed
        step reads the stored pin and lists nothing."""
        pinned = self.store.get(scope)
        if pinned is not None:
            return pinned
        pins = self._skills(scope, skills)
        if servers:
            pins.mcp = await self._list_tools(scope, servers, context)
        if memory is not None:
            pins.memory = await memory()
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


def bind_pins(agent: Agent, pins: Pins) -> Agent:
    """Bind only this brain's MCP catalogues without changing the agent or stored pin."""
    catalogue = {name: pins.mcp.get(name, []) for name in servers(agent.brain)}
    pinned = tuple(tool for tools in catalogue.values() for tool in tools)
    validate_pinned_tools(agent, pinned)
    routes = {tool.name: name for name, tools in catalogue.items() for tool in tools}
    return replace(agent, pinned_tools=pinned, mcp_servers=routes)


def require_pinner(registry: Registry, pinner: Pinner | None) -> None:
    """Refuse a registry that needs pins this host cannot take."""
    if pinner is not None:
        return
    agents = registry.agents.values()
    if any(agent.brain.skills for agent in agents):
        raise FailClosed("Agents with skills need a Pinner (invariant 10)")
    if any(servers(agent.brain) for agent in agents):
        raise FailClosed("Agents with MCP servers need a Pinner")
    if any(memory_index(agent.extensions) is not None for agent in agents):
        raise FailClosed("Agents with memory need a Pinner (invariant 10)")
