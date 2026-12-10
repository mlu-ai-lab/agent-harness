"""What every host builds the same way; a host adds `_runtime`, `_pin` and `_saved`.

`HostBase` refuses agents with skills but no Pinner (invariant 10) and builds the
observers, the event writer and the kernel's `AgentStep`. It runs every agent's
version step and keeps the stamps it records (K9). `AgentRuntime` is the shared
half of one agent's Runtime: its tool specs, step bodies and approval desk.
"""

from collections.abc import Awaitable, Callable, Sequence
from typing import Protocol

from pydantic import JsonValue

from contract.approvals import ApprovalDesk
from contract.attempts import AttemptStore
from contract.pinning import Pinner
from kernel.agent import Agent, FailClosed, Registry
from kernel.brain import Pins
from kernel.events import Events, Keep
from kernel.ids import RunScope
from kernel.observer import Observer, Observers
from kernel.ports import ArgsValidator, EventSink, ModelPort, Runtime, ToolPort
from kernel.steps import AgentStep, ModelStep, ToolStep
from kernel.version import Started, VersionChanged, VersionStamp, resumed

type Stamped = dict[tuple[str, ...], list[VersionStamp]]  # agent path -> oldest first


class StampLog(Protocol):
    """The stamps each thread's latest run recorded (K9)."""

    def begin(self, thread_id: str, run_id: str) -> None:
        """`run_id` is now the thread's latest run."""
        raise NotImplementedError

    def put(self, scope: RunScope, index: int, stamp: VersionStamp) -> None:
        """The `index`th stamp of the agent at `scope.path`; idempotent per index."""
        raise NotImplementedError

    def latest(self, thread_id: str) -> tuple[str, Stamped] | None:
        """The thread's latest run id and its stamps; None before any run."""
        raise NotImplementedError


class MemoryStamps(StampLog):
    """A StampLog for a host with no durability (PlainHost)."""

    def __init__(self) -> None:
        self.runs: dict[str, str] = {}
        self.stamps: dict[
            tuple[str, str], dict[tuple[str, ...], dict[int, VersionStamp]]
        ] = {}

    def begin(self, thread_id: str, run_id: str) -> None:
        self.runs[thread_id] = run_id

    def put(self, scope: RunScope, index: int, stamp: VersionStamp) -> None:
        run = self.stamps.setdefault((scope.thread_id, scope.run_id), {})
        run.setdefault(scope.path, {})[index] = stamp

    def latest(self, thread_id: str) -> tuple[str, Stamped] | None:
        run_id = self.runs.get(thread_id)
        if run_id is None:
            return None
        run = self.stamps.get((thread_id, run_id), {})
        return run_id, {path: [s[i] for i in sorted(s)] for path, s in run.items()}


class HostBase:
    def __init__(
        self,
        registry: Registry,
        *,
        model: ModelPort,
        tools: ToolPort,
        sink: EventSink | None,
        validator: ArgsValidator | None,
        pinner: Pinner | None,
        attempts: AttemptStore | None,
        observers: Sequence[Observer],
        keep: Keep | None = None,
        versions: StampLog | None = None,
    ):
        if pinner is None and any(
            agent.brain.skills for agent in registry.agents.values()
        ):
            raise FailClosed("Agents with skills need a Pinner (invariant 10)")
        self.registry = registry
        self.model = model
        self.tools = tools
        self.pinner = pinner
        self.attempts = attempts
        self.observers = Observers(observers)
        self.events = Events(sink, keep)
        self.versions = versions or MemoryStamps()
        self.agents = AgentStep(
            registry,
            runtime=self._runtime,
            pin=self._pin,
            version=self._version,
            validator=validator,
            observers=self.observers,
            events=self.events,
        )

    async def stamps(self, thread_id: str) -> dict[tuple[str, ...], list[VersionStamp]]:
        """The version stamps the thread's latest run recorded, by agent path,
        oldest first: one per agent, two after an accepted version change (K9)."""
        latest = self.versions.latest(thread_id)
        return {} if latest is None else latest[1]

    def _resumed(
        self, thread_id: str, waiting: Sequence[tuple[str, ...]], accept: bool
    ) -> None:
        """Before the thread's run continues, compare every agent that runs again
        with the current code, and record the stamp each goes on with (K9).

        `waiting` holds the paths of the questions the last segment paused on.
        Only the agents above them run again: their siblings finished before the
        pause. Empty, after a kill, every agent that recorded a stamp may. Every
        agent is checked before any stamp is recorded, so a refusal changes
        nothing.

        A run with no record was started before version stamps: it can't be
        checked, and its saved steps sit one task position off, so it is
        refused, accepted or not (ADR 0043).
        """
        latest = self.versions.latest(thread_id)
        if latest is None:
            raise RuntimeError(
                f"Thread {thread_id!r} has a run started before version stamps"
                " (K9): finish it on the code that started it"
            )
        run_id, recorded = latest
        switched: dict[tuple[str, ...], tuple[int, VersionStamp]] = {}
        for path, stamps in sorted(recorded.items()):
            if waiting and not any(asked[: len(path)] == path for asked in waiting):
                continue
            last = stamps[-1]
            try:
                current = resumed(
                    stamps, self.registry.agents[last.agent], accept=accept
                )
            except VersionChanged as changed:
                changed.add_note(f"Agent {last.agent!r} at /{'/'.join(path)}")
                raise
            if current != last:
                switched[path] = (len(stamps), current)
        for path, (index, current) in switched.items():
            scope = RunScope(thread_id=thread_id, run_id=run_id, path=path)
            self.versions.put(scope, index, current)

    async def _version(self, scope: RunScope, first: Callable[[], Started]) -> Started:
        """The version step at `scope` (`<agent path>/version`), right after the pin
        step, for every agent (K9). Its saved result is what a replay goes on from."""
        agent = scope.model_copy(update={"path": scope.path[:-1]})

        async def body() -> JsonValue:
            began = first()
            self.versions.put(agent, 0, began.stamp)
            return began.model_dump(mode="json")

        return Started.model_validate(await self._saved(scope, body))

    def _saved(
        self, scope: RunScope, body: Callable[[], Awaitable[JsonValue]]
    ) -> Awaitable[JsonValue]:
        """`body` as this host's step at `scope`, saved where the host saves steps."""
        raise NotImplementedError

    def _runtime(self, agent: Agent, scope: RunScope) -> Runtime:
        raise NotImplementedError

    async def _pin(self, scope: RunScope, skills: Sequence[str]) -> Pins:
        raise NotImplementedError


class AgentRuntime:
    """One agent's step bodies under `scope.path`, through its extensions."""

    def __init__(self, host: HostBase, agent: Agent, scope: RunScope):
        self.scope = scope
        self.specs = {tool.name: tool for tool in agent.brain.tools}
        self.model = ModelStep(
            host.model, agent.extensions, host.observers, host.events, agent.brain
        )
        self.tools = ToolStep(host.tools, agent.extensions, host.observers, host.events)
        self.desk = ApprovalDesk.of(agent.extensions, agent.brain.tools)
