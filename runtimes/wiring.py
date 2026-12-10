"""What every host builds the same way; a host adds `_runtime`, `_pin` and `_saved`.

`HostBase` refuses agents with skills but no Pinner (invariant 10) and builds the
observers, the event writer and the kernel's `AgentStep`. It runs every agent's
version step and keeps the stamps it records (K9). The version step also saves
the agent's span id and start time, and the host reports them, with the run's
trace id, to observers that take them (P4, ADR 0061). `AgentRuntime` is the
shared half of one agent's Runtime: its tool specs, step bodies and approval desk.
"""

import secrets
import time
from collections.abc import Awaitable, Callable, Sequence
from contextlib import suppress
from hashlib import sha256

from pydantic import JsonValue, ValidationError

from contract.approvals import ApprovalDesk
from contract.attempts import AttemptStore
from contract.pinning import Pinner
from contract.runs import Stamped, StampLog
from kernel.agent import Agent, FailClosed, Registry
from kernel.brain import Pins
from kernel.context import CredentialResolver, RunContext
from kernel.events import Events, Keep
from kernel.ids import RunScope
from kernel.observer import AgentSpan, Observer, Observers
from kernel.ports import ArgsValidator, EventSink, ModelPort, Runtime, ToolPort
from kernel.steps import AgentStep, Mark, ModelStep, ToolStep
from kernel.version import Started, VersionChanged, VersionStamp, resumed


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
        credentials: CredentialResolver | None = None,
        marks: Mark | None = None,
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
        self.credentials = credentials  # what `ToolContext.secret` asks (K6)
        self.marks = marks  # a durable host's capped model call marks (ADR 0062)
        self.observers = Observers(observers)
        self.events = Events(sink, keep)
        self.versions = versions or MemoryStamps()
        # The trace id of the run each thread's execution is running (P4).
        self.traces: dict[str, str] = {}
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
            # The agent's span, allocated where its start is saved, so every
            # process that runs the agent's steps parents them on it (P4).
            return {**began.model_dump(mode="json"), "span": allocated_span()}

        saved = await self._saved(scope, body)
        began = Started.model_validate(saved)
        span = saved.get("span") if isinstance(saved, dict) else None
        self.observers.agent_span(agent, self._span(agent, span), began.stamp)
        return began

    def _span(self, agent: RunScope, saved: JsonValue) -> AgentSpan:
        """The agent's span in its run's trace: as its version step saved it, or,
        for an agent started before #101, an id derived from its path. Never
        raises: tracing can't stop a run (invariant 18)."""
        trace_id = self.traces.get(agent.thread_id) or derived_trace_id(agent.run_id)
        if isinstance(saved, dict):
            with suppress(ValidationError):
                return AgentSpan.model_validate({**saved, "trace_id": trace_id})
        path = "/".join(agent.path)
        span_id = sha256(f"{trace_id}/{path}".encode()).hexdigest()[:16]
        return AgentSpan(trace_id=trace_id, span_id=span_id, started_at=time.time_ns())

    def _saved(
        self, scope: RunScope, body: Callable[[], Awaitable[JsonValue]]
    ) -> Awaitable[JsonValue]:
        """`body` as this host's step at `scope`, saved where the host saves steps."""
        raise NotImplementedError

    def _runtime(self, agent: Agent, scope: RunScope, context: RunContext) -> Runtime:
        raise NotImplementedError

    async def _pin(self, scope: RunScope, skills: Sequence[str]) -> Pins:
        raise NotImplementedError


def new_trace_id() -> str:
    """A random trace id, generated once when a run starts (P4)."""
    while int(trace_id := secrets.token_hex(16), 16) == 0:
        pass
    return trace_id


def derived_trace_id(run_id: str) -> str:
    """The trace id of a run saved before #101, which has none: from its run id."""
    return sha256(run_id.encode()).hexdigest()[:32]


def allocated_span() -> dict[str, JsonValue]:
    """A new agent span's id and start time, for its version step to save."""
    while int(span_id := secrets.token_hex(8), 16) == 0:
        pass
    return {"span_id": span_id, "started_at": time.time_ns()}


class AgentRuntime:
    """One agent's step bodies under `scope.path`, through its extensions, acting
    under the run's `context`, which its sub-agents inherit (K6)."""

    def __init__(
        self, host: HostBase, agent: Agent, scope: RunScope, context: RunContext
    ):
        self.scope, self.context = scope, context
        self.specs = {tool.name: tool for tool in agent.brain.tools}
        self.model = ModelStep(
            host.model,
            agent.extensions,
            host.observers,
            host.events,
            agent.brain,
            mark=host.marks,
        )
        self.tools = ToolStep(
            host.tools,
            agent.extensions,
            host.observers,
            host.events,
            context=context,
            credentials=host.credentials,
        )
        self.desk = ApprovalDesk.of(agent.extensions, agent.brain.tools)
