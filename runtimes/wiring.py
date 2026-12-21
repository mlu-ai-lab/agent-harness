"""What every host builds the same way; a host adds `_runtime` and `_saved`.

`HostBase` refuses agents with skills but no Pinner (invariant 10) and builds the
observers, the event writer and the shared agent step. It runs every agent's
version step and keeps the stamps it records (K9). The version step also saves
the agent's span id and start time, and the host reports them, with the run's
trace id, to observers that take them (P4, ADR 0061). `AgentRuntime` is the
shared half of one agent's Runtime: its tool specs, step bodies and approval desk.
"""

import asyncio
import secrets
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from contextlib import suppress
from functools import cached_property, partial
from hashlib import sha256
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

from pydantic import JsonValue, ValidationError

from contract.agent import (
    AgentStep,
)
from contract.approvals import ApprovalDesk
from contract.attempts import AttemptStore
from contract.charges import (
    CallCeiling,
    ModelSettlement,
    SaveOutcome,
)
from contract.client_tools import bind_client_tools
from contract.events import Events
from contract.extras import MissingExtra
from contract.forks import ForkPrincipal, ForkSource, reusable
from contract.model_step import (
    ModelStep,
)
from contract.observer import AgentSpan, Observer, Observers
from contract.pinning import MemoryIndex, Pinner, PinStore, memory_index, require_pinner
from contract.recording import RunRecords
from contract.run_input import RunTask
from contract.runs import CallMarks, RunRequest, RunRequests, Stamped, StampLog
from contract.spend import SpendGuard, SpendStore
from contract.sqlite import (
    SQLiteAnswerStore,
    SQLiteAPIKeys,
    SQLiteApprovalStore,
    SQLiteAttemptStore,
    SQLiteAuditLog,
    SQLiteCallMarks,
    SQLiteErasureStore,
    SQLiteFeedbackStore,
    SQLiteForkLog,
    SQLiteInboxStore,
    SQLiteLedgerStore,
    SQLiteMCPTokenRows,
    SQLiteOutboxStore,
    SQLitePinStore,
    SQLiteRecordingStore,
    SQLiteRetentionStore,
    SQLiteRunFiles,
    SQLiteRunRequests,
    SQLiteSandboxLog,
    SQLiteSegmentStore,
    SQLiteSpendStore,
    SQLiteStampLog,
    SQLiteStartKeys,
    SQLiteThreadLock,
    SQLiteThreadOwners,
    SQLiteTimeline,
)
from contract.sqlite import migrations as sqlite_migrations
from contract.sqlite import schema_version as sqlite_version
from contract.version import Started, VersionChanged, VersionStamp, resumed, started
from features.memory import MemoryExtension
from kernel.agent import Agent, FailClosed, Registry
from kernel.brain import Pins, servers
from kernel.context import CredentialResolver, RunContext
from kernel.control import Boundary, StopReason
from kernel.ids import PIN, RunScope, child_scope, parent_scope
from kernel.pipeline import Extension
from kernel.ports import (
    ArgsValidator,
    EventSink,
    ModelPort,
    RunStatus,
    Runtime,
    ToolPort,
)
from kernel.steps import (
    ToolStep,
)
from ports.jsonschema import JsonSchemaValidator
from ports.postgres import (
    PostgresAnswerStore,
    PostgresAPIKeys,
    PostgresApprovalStore,
    PostgresAttemptStore,
    PostgresAuditLog,
    PostgresCallMarks,
    PostgresErasureStore,
    PostgresFeedbackStore,
    PostgresForkLog,
    PostgresInboxStore,
    PostgresLeaseStore,
    PostgresLedgerStore,
    PostgresMCPTokenRows,
    PostgresOutboxStore,
    PostgresPinStore,
    PostgresRecordingStore,
    PostgresRetentionStore,
    PostgresRunFiles,
    PostgresRunRequests,
    PostgresSandboxLog,
    PostgresSegmentStore,
    PostgresStampLog,
    PostgresStartKeys,
    PostgresThreadLock,
    PostgresThreadOwners,
    PostgresTimeline,
)
from ports.postgres import migrations as postgres_migrations
from ports.postgres import schema_version as postgres_version

if TYPE_CHECKING:
    from ports.postgres import Pool


class Backend:
    """Every store of one database (ADR 0046): a `postgresql://` URL is a
    Postgres database, anything else a SQLite file. Each store is opened when
    first used, so a host creates only the tables it uses. `pool`: the
    server's one shared Postgres pool, which every Postgres store takes its
    connections from (#110, ADR 0085)."""

    def __init__(self, database: Path | str, *, pool: Pool | None = None):
        url = isinstance(database, str) and database.startswith("postgresql://")
        if pool is not None and not url:
            raise ValueError("A shared pool needs a Postgres database URL")
        # One lock folder per SQLite file, however its path was written.
        self.database: Path | str = database if url else Path(database).resolve()
        self.pool = pool

    def _open[S, P](self, sqlite: Callable[[Path], S], postgres: Callable[..., P]):
        database = self.database
        if isinstance(database, str):
            return postgres(database, pool=self.pool)
        return sqlite(database)

    @cached_property
    def erasure(self):
        return self._open(SQLiteErasureStore, PostgresErasureStore).rows()

    @cached_property
    def mcp_tokens(self):
        return self._open(SQLiteMCPTokenRows, PostgresMCPTokenRows)

    @cached_property
    def ledger(self):
        return self._open(SQLiteLedgerStore, PostgresLedgerStore)

    @cached_property
    def approvals(self):
        return self._open(SQLiteApprovalStore, PostgresApprovalStore)

    @cached_property
    def pins(self):
        return self._open(SQLitePinStore, PostgresPinStore)

    @cached_property
    def attempts(self):
        return self._open(SQLiteAttemptStore, PostgresAttemptStore)

    @cached_property
    def outbox(self):
        return self._open(SQLiteOutboxStore, PostgresOutboxStore)

    @cached_property
    def recordings(self):
        return self._open(SQLiteRecordingStore, PostgresRecordingStore)

    @cached_property
    def run_files(self):
        return self._open(SQLiteRunFiles, PostgresRunFiles)

    @cached_property
    def stamps(self):
        return self._open(SQLiteStampLog, PostgresStampLog)

    @cached_property
    def segments(self):
        return self._open(SQLiteSegmentStore, PostgresSegmentStore)

    @cached_property
    def answers(self):
        return self._open(SQLiteAnswerStore, PostgresAnswerStore)

    @cached_property
    def marks(self):
        return self._open(SQLiteCallMarks, PostgresCallMarks)

    @cached_property
    def threads(self):
        return self._open(SQLiteThreadLock, PostgresThreadLock)

    @cached_property
    def retention_threads(self):
        if isinstance(self.database, str):
            return PostgresThreadLock(self.database, pool=self.pool, idle_only=True)
        return self.threads

    @cached_property
    def inbox(self):
        return self._open(SQLiteInboxStore, PostgresInboxStore)

    @cached_property
    def audit(self):
        return self._open(SQLiteAuditLog, PostgresAuditLog)

    @cached_property
    def feedback(self):
        """Ratings and labels on runs, per tenant (E4)."""
        return self._open(SQLiteFeedbackStore, PostgresFeedbackStore)

    @cached_property
    def owners(self):
        """Which tenant owns each thread (S3)."""
        return self._open(SQLiteThreadOwners, PostgresThreadOwners)

    def require_start_tenant(self, thread_id: str, context: RunContext) -> None:
        """Only its owning tenant's context can start a run on an HTTP thread."""
        owner = self.owners.owner(thread_id)
        if owner is not None and context.tenant_id != owner:
            raise FailClosed("Run context must match the HTTP thread's owning tenant")

    @cached_property
    def api_keys(self):
        """API key records and digests (S3)."""
        return self._open(SQLiteAPIKeys, PostgresAPIKeys)

    @cached_property
    def start_keys(self):
        """The start keys behind Idempotency-Key and webhook ids (S5)."""
        return self._open(SQLiteStartKeys, PostgresStartKeys)

    @cached_property
    def sandboxes(self):
        """The sandbox log and index (F7)."""
        return self._open(SQLiteSandboxLog, PostgresSandboxLog)

    @cached_property
    def retention(self):
        return self._open(SQLiteRetentionStore, PostgresRetentionStore)

    def current(self) -> bool:
        """Whether the database is at this code's last migration, read without
        opening a store (opening one migrates): the inspector's check (#51)."""
        database = self.database
        if isinstance(database, str):
            return postgres_version(database, pool=self.pool) >= len(
                postgres_migrations()
            )
        return sqlite_version(database) >= len(sqlite_migrations())

    @cached_property
    def requests(self) -> RunRequests:
        return self._open(SQLiteRunRequests, PostgresRunRequests)

    @cached_property
    def leases(self) -> PostgresLeaseStore:
        if not isinstance(self.database, str):
            raise ValueError("Workers need Postgres: SQLite runs in one process")
        return PostgresLeaseStore(self.database, pool=self.pool)

    def tag(
        self,
        thread_id: str,
        run_id: str,
        agent: str,
        task: RunTask,
        max_cost_usd: float | None,
        context: RunContext,
        code_version: str | None,
    ) -> None:
        if code_version is not None:
            self.requests.put(
                thread_id,
                RunRequest(
                    run_id=run_id,
                    agent=agent,
                    task=task,
                    max_cost_usd=max_cost_usd,
                    context=context,
                    code_version=code_version,
                ),
            )

    @cached_property
    def spend(self) -> SpendStore:
        """SQLite's twin, or the pinned PostgresSpendStore (F8)."""
        database = self.database
        if not isinstance(database, str):
            return SQLiteSpendStore(database)
        from ports.harness import harness_spend_store

        return harness_spend_store(database, pool=self.pool)

    @cached_property
    def timeline(self):
        """The run timeline the inspector reads (S8)."""
        return self._open(SQLiteTimeline, PostgresTimeline)

    @cached_property
    def forks(self):
        """Each fork's source (S8)."""
        return self._open(SQLiteForkLog, PostgresForkLog)


class Forks(Protocol):
    """A host's `Host.fork` that can take the new thread's id (S8): a caller
    that must know the thread before the run ends (the run API) names it."""

    async def fork(
        self, thread_id: str, *, from_step: int, into: str | None = None
    ) -> RunStatus:
        raise NotImplementedError

    async def fork_for(
        self, thread_id: str, *, from_step: int, into: str, principal: ForkPrincipal
    ) -> RunStatus:
        raise NotImplementedError


def forked(
    backend: Backend,
    source: ForkSource,
    thread_id: str,
    run_id: str,
    context: RunContext,
) -> None:
    """What a host does before a fork's first step (S8, ADR 0122).

    The new thread takes its source's owner (S3), so every row the fork writes
    carries that tenant; a thread another tenant owns is refused. The fork log
    records the source. The source's recordings and decisions for the steps the
    fork reuses join the fork's own recording, so the fork replays (E2) and
    forks again like any run.
    """
    owner = backend.owners.owner(source.thread_id)
    if owner is not None:
        user = context.user_id or "fork"
        if backend.owners.claim(thread_id, tenant_id=owner, user_id=user) != owner:
            raise ValueError(f"Thread {thread_id!r} belongs to another tenant")
    backend.forks.put(thread_id, run_id, source)
    recordings = backend.recordings
    k, moved = source.from_step, {"thread_id": thread_id, "run_id": run_id}
    for recording in recordings.run(source.run_id):
        if recording.thread_id == source.thread_id and reusable(recording.path, k):
            recordings.put(recording.model_copy(update=moved))
    if isinstance(recordings, RunRecords):
        for decided in recordings.decisions(source.run_id):
            if decided.thread_id == source.thread_id and reusable(decided.path, k):
                recordings.decide(decided.model_copy(update=moved))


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
        versions: StampLog | None = None,
        credentials: CredentialResolver | None = None,
        marks: CallMarks | None = None,
        spend: SpendGuard | None = None,
        durable_model: bool = False,
    ):
        require_pinner(registry, pinner)
        self.registry = registry
        self.model = model
        self.tools = tools
        self.pinner = pinner
        self.attempts = attempts
        self.credentials = credentials  # what `ToolContext.secret` asks (K6)
        self.spend = spend
        self.model_marks, self.durable_model = marks, durable_model
        observers = list(observers)
        with suppress(MissingExtra):
            from ports.harness import CacheObserver

            observers.append(CacheObserver())
        self.observers = Observers(observers)
        self.events = Events(sink)
        self.versions = versions or MemoryStamps()
        # The trace id of the run each thread's execution is running (P4).
        self.traces: dict[str, str] = {}
        if spend is not None and validator is None:
            validator = JsonSchemaValidator()
        self.agents = AgentStep(
            registry,
            runtime=self._runtime,
            pin=self._pin,
            version=self._version,
            validator=validator,
            observers=self.observers,
            events=self.events,
        )

    def _validate_spend(self, context: RunContext) -> None:
        validate = getattr(self.spend, "validate_context", None)
        if validate is not None:
            validate(context)

    replaying = False

    def _boundary(
        self, scope: RunScope, kinds: frozenset[str], finish: bool
    ) -> Boundary:
        raise NotImplementedError

    def _stop_reason(self, scope: RunScope) -> StopReason | None:
        raise NotImplementedError

    def _save_stop(self, scope: RunScope, reason: StopReason) -> StopReason:
        raise NotImplementedError

    async def _wait_stop(self, scope: RunScope) -> StopReason:
        while (reason := self._stop_reason(scope)) is None:
            # A sender may be in another process. Read the committed request
            # while the model is in flight, with no connection held across awaits.
            await asyncio.sleep(0.025)
        return reason

    def _desk(self, agent: Agent) -> ApprovalDesk:
        """The C2 rules `agent`'s ask step settles its questions by: its tools'
        TTLs, and those of the tools only its model sees (`ask_user`, F9)."""
        shown = getattr(agent.brain, "model_tools", ()) or ()
        return ApprovalDesk.of(agent.extensions, [*agent.tools, *shown])

    async def stamps(self, thread_id: str) -> dict[tuple[str, ...], list[VersionStamp]]:
        """The version stamps the thread's latest run recorded, by agent path,
        oldest first: one per agent, two after an accepted version change (K9)."""
        latest = self.versions.latest(thread_id)
        return {} if latest is None else latest[1]

    def _resumed(
        self,
        thread_id: str,
        waiting: Sequence[tuple[str, ...]],
        accept: bool,
        *,
        task: RunTask = "",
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
            agent = self.registry.agents[last.agent]
            if not path:
                agent = bind_client_tools(agent, task)
            scope = RunScope(thread_id=thread_id, run_id=run_id, path=path)
            try:
                store: PinStore | None = getattr(self.pinner, "store", None)
                pins = store.get(child_scope(scope, PIN)) if store is not None else None
                current = resumed(stamps, agent, accept=accept, pins=pins)
            except VersionChanged as changed:
                changed.add_note(f"Agent {last.agent!r} at /{'/'.join(path)}")
                raise
            if current != last:
                switched[path] = (len(stamps), current)
        for path, (index, current) in switched.items():
            scope = RunScope(thread_id=thread_id, run_id=run_id, path=path)
            self.versions.put(scope, index, current)

    async def _version(
        self,
        scope: RunScope,
        agent: Agent,
        task: RunTask,
        pins: Pins,
        previous: Mapping[str, JsonValue] | None,
    ) -> dict[str, JsonValue]:
        """The version step at `scope` (`<agent path>/version`), right after the pin
        step, for every agent (K9). Its saved result is what a replay goes on from."""
        agent_scope = parent_scope(scope)

        async def body() -> JsonValue:
            began = started(agent, task, pins, previous)
            self.versions.put(agent_scope, 0, began.stamp)
            # The agent's span, allocated where its start is saved, so every
            # process that runs the agent's steps parents them on it (P4).
            return {**began.model_dump(mode="json"), "span": allocated_span()}

        saved = await self._saved(scope, body)
        began = Started.model_validate(saved)
        span = saved.get("span") if isinstance(saved, dict) else None
        self.observers.agent_span(
            agent_scope, self._span(agent_scope, span), began.stamp
        )
        return began.state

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

    async def _pin(self, scope: RunScope, agent: Agent, context: RunContext) -> Pins:
        """The pin step at `scope` (`<agent path>/pin`), before `brain.start` (C3):
        the agent's skills, its MCP servers' tool lists listed inside the step
        with the run's credentials (P3), and its memory block's scope and, for a
        built-in provider, the scope's memories (F3).

        An agent with no MCP servers and no memory under a Pinner with no skill
        library gets no step, as before MCP, so runs in flight keep their task
        positions."""
        pinner, skills = self.pinner, agent.brain.skills
        named = servers(agent.brain)
        index = memory_index(agent.extensions)
        bare = isinstance(pinner, Pinner) and pinner.library is None
        if pinner is None or (bare and not named and index is None):
            return Pins()
        memory = None
        if index is not None:
            memory = partial(index.pin_memory, context, agent.brain.name)

        async def body() -> JsonValue:
            if named or memory is not None:
                pins = await pinner.capture(
                    scope, skills, named, context, memory=memory
                )
            else:
                pins = pinner.pin(scope, skills)
            self.events.pinned(scope, pins)
            return pins.model_dump(mode="json")

        return Pins.model_validate(await self._saved(scope, body))


def bound_extensions(extensions: Sequence[Extension], store: PinStore) -> list:
    """`extensions` with each memory block bound to the host's pin store (F3): a
    copy per runtime, so one Agent can serve two hosts."""
    bound = [e.bound(store) if isinstance(e, MemoryIndex) else e for e in extensions]
    for block in bound:
        if isinstance(block, MemoryExtension) and block.redactor is None:
            from ports.harness import HarnessRedactor

            block.redactor = HarnessRedactor()
    return bound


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
        self,
        host: HostBase,
        agent: Agent,
        scope: RunScope,
        context: RunContext,
        *,
        save_outcome: SaveOutcome | None = None,
    ):
        self.control_host, self.scope, self.context = host, scope, context
        self.fork_boundaries: ForkBoundaries | None = None
        self.model_turns = 0
        self.specs = {tool.name: tool for tool in agent.tools}
        read_stop = None if host.replaying else lambda: host._stop_reason(scope)
        self.model_accounting = ModelSettlement(
            marks=host.model_marks,
            save=save_outcome,
            ceiling=host.model.ceiling if isinstance(host.model, CallCeiling) else None,
            read_stop=read_stop,
            durable=host.durable_model,
            replaying=host.replaying,
        )
        self.model = ModelStep(
            host.model,
            agent.extensions,
            host.observers,
            host.events,
            agent.brain,
            effect_call=host.observers.around_call,
            accounting=self.model_accounting,
            wait_stop=None if host.replaying else lambda: host._wait_stop(scope),
            save_stop=None
            if host.replaying
            else lambda reason: host._save_stop(scope, reason),
            replaying=host.replaying,
        )
        extensions = agent.extensions
        if memory_index(extensions) is not None and host.pinner is not None:
            extensions = bound_extensions(extensions, host.pinner.store)
        self.tools = ToolStep(
            host.tools,
            extensions,
            host.observers,
            host.events,
            context=context,
            effect_call=host.observers.around_call,
            credentials=host.credentials,
            mcp_servers=agent.mcp_servers,
        )
        self.desk = host._desk(agent)

    def boundary(
        self,
        path: tuple[str, ...],
        kinds: frozenset[str] = frozenset(),
        *,
        finish: bool = False,
    ) -> Boundary:
        scoped = self.scope.model_copy(update={"path": (*self.scope.path, *path)})
        if (
            self.fork_boundaries is not None
            and not self.scope.path
            and self.model_turns < self.fork_boundaries.from_step
        ):
            return self.fork_boundaries.reuse(scoped)
        return self.control_host._boundary(scoped, kinds, finish)


class ForkBoundaries:
    """Input consumed by the source's reused turns, kept under the fork's keys."""

    def __init__(self, backend: Backend, source: ForkSource):
        self.from_step = source.from_step
        self.store = backend.recordings
        self.saved = self.store.boundaries(source.thread_id, source.run_id)

    def reuse(self, scope: RunScope) -> Boundary:
        saved = self.saved.get(scope.path, Boundary())
        if saved.messages:
            self.store.keep_boundary(scope, saved)
        return saved
