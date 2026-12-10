"""The kernel loop run durably on LangGraph's functional API with SQLite (R1).

The only module that imports LangGraph (invariant 1). The run is one entrypoint
whose input (thread, run id, agent, task, cost cap, run context) is the first
checkpoint. Every step is its own `@task`, named by its effect path and called
in the kernel's listed order: model and tool calls, sub-agents (invariant 5), each
question, and each agent's pin step at `<agent path>/pin` (C3) and version step
right after it at `<agent path>/version` (K9). A task's first action counts its
attempt (ADR 0009). No task has a retry policy (invariant 13), and every invoke
passes `durability="sync"`.

Three things LangGraph doesn't give on its own, and how this module adds them:

- Saves before the next step. LangGraph hands each finished task's writes, and
  the input checkpoint, to a background task, so a kill right after a step can
  lose its result, and a kill in the first step can lose the run id. The saver
  here writes inside those calls, which LangGraph starts eagerly, so a step's
  result is on disk before its caller sees it.
- One pause for every open question. Only the entrypoint's own interrupt
  reaches the thread's state, so the entrypoint re-raises one interrupt that
  carries every question asked in this invocation, sub-agents' included (C2).
- One live execution per thread. An exclusive `flock` per thread, held for the
  whole of `start` or `resume`; a second caller, in this process or another,
  gets `ThreadBusy`. The kernel releases the lock only when the holder returns
  or its process is gone, so a process that looks dead but still runs is never
  overlapped by a replay.

UI events (C5): each `start`/`resume` call is one segment, one AG-UI run
`<run_id>.<segment>`. The entrypoint writes RUN_STARTED once the run id is saved
(it is the saved input), and RUN_FINISHED with the result, or with every open
interrupt when it pauses. A sub-agent's step writes SUBAGENT_STARTED in each
segment it runs in and SUBAGENT_FINISHED (suspended) when it pauses there.
Everything else is written by the kernel's step bodies; replayed saved steps
write nothing, and a step that re-runs writes keys that are already stored.
"""

import asyncio
import fcntl
import json
import os
import re
import time
from collections.abc import (
    AsyncIterator,
    Awaitable,
    Callable,
    Coroutine,
    Generator,
    Mapping,
    Sequence,
)
from contextlib import closing, contextmanager, suppress
from hashlib import sha256
from pathlib import Path
from typing import Any, Literal
from uuid import uuid4

from langgraph.checkpoint.base import (
    ChannelVersions,
    Checkpoint,
    CheckpointMetadata,
    CheckpointTuple,
)
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.errors import GraphBubbleUp, GraphInterrupt, is_invalid_resume
from langgraph.func import entrypoint, task
from langgraph.pregel import Pregel
from langgraph.types import Command, Interrupt, interrupt
from pydantic import BaseModel, ConfigDict, JsonValue, ValidationError

from contract.attempts import AttemptStore
from contract.fence import ThreadBusy
from contract.pinning import Pinner
from contract.sqlite import connect
from kernel.agent import Agent, Registry, run_cap
from kernel.brain import Pins
from kernel.context import CredentialResolver, RunContext
from kernel.effects import (
    AgentResult,
    ApprovalRequest,
    AskHuman,
    CallLLM,
    CallTool,
    Decision,
    EffectResult,
    ModelFailure,
    RunAgent,
)
from kernel.ids import RunScope, child_scope
from kernel.observer import EffectContext, Observer, RunInfo
from kernel.ports import (
    ArgsValidator,
    EventSink,
    Finished,
    Host,
    HumanPort,
    ModelPort,
    ModelResult,
    Paused,
    RunStatus,
    ToolPort,
)
from kernel.steps import report_settled
from kernel.version import VersionStamp
from runtimes.wiring import AgentRuntime, HostBase, Stamped, StampLog


class _Answer(Decision):
    """The interrupt's response schema: our `Decision`, validated strictly.

    The kernel reads a decision strictly (ADR 0011); LangGraph's default lax
    validation would turn `"approved": "yes"` into an approval.
    """

    model_config = ConfigDict(strict=True, title="Decision")


class LangGraphHost(HostBase, Host):
    def __init__(
        self,
        registry: Registry,
        *,
        model: ModelPort,
        tools: ToolPort,
        human: HumanPort | None = None,  # unused: this host pauses instead
        sink: EventSink | None = None,
        validator: ArgsValidator | None = None,
        pinner: Pinner | None = None,
        attempts: AttemptStore | None = None,
        observers: Sequence[Observer] = (),
        database: Path | str | None = None,
        credentials: CredentialResolver | None = None,
    ):
        if database is None:
            raise ValueError("LangGraphHost needs the SQLite database for checkpoints")
        if isinstance(database, str) and database.startswith("postgresql://"):
            raise NotImplementedError("#97: LangGraphHost on Postgres")
        database = Path(database).resolve()  # one lock path per file
        self.stamp_log = stamps = _Stamps(database)
        super().__init__(
            registry,
            model=model,
            tools=tools,
            sink=sink,
            validator=validator,
            pinner=pinner,
            attempts=attempts,
            observers=observers,
            keep=_kept,
            versions=stamps,
            credentials=credentials,
        )
        self.database = database
        self.fence = _Fence(database)
        self.segments = _Segments(database)
        self.answers = _Answers(database)
        # Questions asked in the invocation running each thread (one, by the fence).
        self.asked: dict[str, dict[str, Interrupt]] = {}
        # When each delivered answer arrived, by approval id, for that invocation.
        self.received: dict[str, dict[str, float]] = {}
        # The run each thread's invocation replays, as its entrypoint read it.
        self.runs: dict[str, RunInfo] = {}
        # The segment the invocation running each thread is.
        self.segment: dict[str, int] = {}

    async def start(
        self,
        thread_id: str,
        agent: str,
        task: str,
        *,
        max_cost_usd: float | None = None,
        context: RunContext | None = None,
    ) -> RunStatus:
        """Start a new run; refused while the thread's run is paused or was killed.

        A killed run may have side effects in flight under its run id, so it is
        resumed, never silently replaced. A run that raised is over (K2).
        """
        context = context or RunContext()
        run_cap(max_cost_usd, context)  # a bad cap fails before anything is saved
        return await _drained(
            self._start(thread_id, agent, task, max_cost_usd, context)
        )

    async def resume(
        self,
        thread_id: str,
        answers: Mapping[str, Decision],
        *,
        accept_new_version: bool = False,
    ) -> RunStatus:
        """Continue a paused or killed run; answers apply by approval id.

        An answer for an id that isn't open is ignored, so sending the same
        answers twice is harmless. Unanswered questions are asked again. Typed
        answers are saved with their arrival time before the run continues, so
        a kill while they are being recorded loses none of them, and expiry is
        judged by when they arrived, not when a replay reads them (C2).

        Before anything runs, every agent that runs again is compared with its
        recorded stamp: a changed model, tool schema, tool policy or answer
        schema raises `VersionChanged` unless `accept_new_version`, a state
        version with no upgrade path raises it always, and a refused resume
        changes nothing (K9). A run started before version stamps is refused,
        accepted or not (ADR 0043).
        """
        return await _drained(self._resume(thread_id, answers, accept_new_version))

    async def _start(
        self,
        thread_id: str,
        agent: str,
        task: str,
        max_cost_usd: float | None,
        context: RunContext,
    ) -> RunStatus:
        self.registry.agents[agent]  # an unknown agent fails before anything is saved
        with self.fence.hold(thread_id), self._saver() as saver:
            graph = self._graph(saver)
            state = await graph.aget_state(_config(thread_id))
            if state.interrupts:
                raise RuntimeError(f"Thread {thread_id!r} has a paused run: resume it")
            if state.next and not any(t.error for t in state.tasks):
                raise RuntimeError(
                    f"Thread {thread_id!r} has an unfinished run: resume it"
                )
            run = {
                "thread_id": thread_id,
                "run_id": str(uuid4()),  # saved with the first checkpoint
                "agent": agent,
                "task": task,
                "max_cost_usd": max_cost_usd,  # read back on every resume (K11)
                # Read back on every resume, never re-supplied; only the
                # credentials handle, never a secret (K6).
                "context": context.model_dump(mode="json"),
            }
            self.versions.begin(thread_id, run["run_id"])
            return await self._invoke(
                graph, thread_id, run, self.segments.first(thread_id)
            )

    async def _resume(
        self, thread_id: str, answers: Mapping[str, Decision], accept: bool
    ) -> RunStatus:
        with self.fence.hold(thread_id), self._saver() as saver:
            graph = self._graph(saver)
            state = await graph.aget_state(_config(thread_id))
            if not state.next or any(t.error for t in state.tasks):
                # Nothing left, or a run that raised: replaying won't fix it (K2).
                raise RuntimeError(f"Thread {thread_id!r} has no run to resume")
            # A killed segment leaves its answered questions in the saved state,
            # so only a pause this host saw end its segment names who waits.
            self._resumed(thread_id, self.stamp_log.waiting(thread_id), accept)
            ids = {_request(i).approval_id: i.id for i in state.interrupts}
            given = {key: value for key, value in answers.items() if key in ids}
            saved = self.answers.deliver(thread_id, ids, given, time.time())
            resume = {ids[key]: _wire(value) for key, value in given.items()}
            resume |= {ids[key]: answer for key, (answer, _) in saved.items()}
            self.received[thread_id] = {key: at for key, (_, at) in saved.items()}
            try:
                return await self._invoke(
                    graph,
                    thread_id,
                    Command(resume=resume),
                    self.segments.next(thread_id),
                )
            finally:
                del self.received[thread_id]

    async def _invoke(
        self, graph: Pregel, thread_id: str, input: object, segment: int
    ) -> RunStatus:
        """One segment: observers see it start and end with its status."""
        config = _config(thread_id)
        self.asked[thread_id] = {}
        self.segment[thread_id] = segment
        self.stamp_log.paused(thread_id, [])  # until this segment ends in a pause
        try:
            output = await graph.ainvoke(input, config, durability="sync")
            state = await graph.aget_state(config)
            status: RunStatus
            if state.interrupts:
                requests = [_request(i) for i in state.interrupts]
                status = Paused(
                    run_id=requests[0].scope.run_id, segment=segment, requests=requests
                )
                self.stamp_log.paused(thread_id, [r.scope.path for r in requests])
            else:
                status = Finished(
                    run_id=output["run_id"],
                    result=AgentResult.model_validate(output["result"]),
                )
            self.observers.run_finished(self.runs[thread_id], status)
            return status
        finally:
            del self.asked[thread_id], self.segment[thread_id]
            self.runs.pop(thread_id, None)

    @contextmanager
    def _saver(self) -> Generator[SqliteSaver]:
        with closing(connect(self.database)) as db:
            db.isolation_level = "DEFERRED"  # each save is one transaction
            yield _SyncSaver(db)

    def _graph(self, saver: SqliteSaver) -> Pregel:
        @entrypoint(checkpointer=saver)
        async def run(start: dict[str, Any]) -> dict[str, JsonValue]:
            # Replayed from the saved input on every resume: the run id is read
            # back, never regenerated.
            scope = RunScope(
                thread_id=start["thread_id"], run_id=start["run_id"], path=()
            )
            agent = self.registry.agents[start["agent"]]
            # A run saved before K6 has no context: it acts for nobody.
            context = RunContext.model_validate(start.get("context", {}))
            run = RunInfo(
                thread_id=scope.thread_id,
                run_id=scope.run_id,
                agent=start["agent"],
                context=context,
            )
            self.runs[scope.thread_id] = run
            self.observers.run_started(run)  # once per segment, as RUN_STARTED
            self.observers.run_input(run, start["task"], start.get("max_cost_usd"))
            segment = self.segment[scope.thread_id]
            # The run id is saved by now (it is the saved input), so a kill from
            # here on is resumed under the run id this event names (X9).
            self.events.run_started(scope, segment)
            try:
                result = await self.agents.start(
                    agent,
                    start["task"],
                    scope,
                    self.registry.run_step_budget,
                    run_cap(start.get("max_cost_usd"), context),
                    context,
                )
            except GraphInterrupt:
                # Only this interrupt reaches the thread's state, so it carries
                # every open question, parallel sub-agents' included (C2).
                asked = sorted(
                    self.asked[scope.thread_id].values(),
                    key=lambda i: _order(_request(i)),
                )
                if asked:  # the segment ends in a pause: one interrupt per question
                    requests = [_request(i) for i in asked]
                    self.events.run_paused(scope, segment, requests)
                raise GraphInterrupt(tuple(asked)) from None
            self.events.run_finished(scope, segment, result)
            return {"run_id": scope.run_id, "result": result.model_dump(mode="json")}

        return run

    def _runtime(self, agent: Agent, scope: RunScope, context: RunContext) -> _Runtime:
        return _Runtime(self, agent, scope, context)

    async def _pin(self, scope: RunScope, skills: Sequence[str]) -> Pins:
        """The pin step at `scope` (`<agent path>/pin`), before `brain.start` (C3)."""
        pinner = self.pinner
        if pinner is None:
            return Pins()  # nothing to read, so no step

        async def body(attempt: int) -> JsonValue:
            pins = pinner.pin(scope, skills)
            self.events.pinned(scope, pins)
            return pins.model_dump(mode="json")

        return Pins.model_validate(await self.step(scope, body))

    def _saved(
        self, scope: RunScope, body: Callable[[], Awaitable[JsonValue]]
    ) -> Awaitable[JsonValue]:
        """`body` as a task at `scope`, counting its attempt first, like the pin step."""
        return self.step(scope, lambda attempt: body())

    def step(
        self, scope: RunScope, body: Callable[[int], Awaitable[JsonValue]]
    ) -> Awaitable[JsonValue]:
        """One durable step at `scope`; its first action counts its attempt."""

        async def counted() -> JsonValue:
            attempt = 1 if self.attempts is None else self.attempts.increment(scope)
            return await body(attempt)

        return _task(scope.path, counted)


class _Runtime(AgentRuntime):
    """One agent's steps under `scope.path`, each its own task, registered in call order."""

    def __init__(
        self, host: LangGraphHost, agent: Agent, scope: RunScope, context: RunContext
    ):
        super().__init__(host, agent, scope, context)
        self.host = host

    def llm(self, effect: CallLLM) -> Awaitable[ModelResult]:
        scope = child_scope(self.scope, effect.effect_id)

        async def body(attempt: int) -> JsonValue:
            try:
                result = await self.model.run(effect, scope, attempt)
            except ModelFailure as failure:
                # Saved like any result, so a replay hands the kernel the same
                # failure without calling the model again (K5).
                return {"failure": failure.kind, "message": str(failure)}
            return result.model_dump(mode="json")

        return _model_result(self.host.step(scope, body))

    def tool(self, effect: CallTool) -> Awaitable[EffectResult]:
        scope = child_scope(self.scope, effect.effect_id)
        spec = self.specs[effect.call.name]

        async def body(attempt: int) -> JsonValue:
            result = await self.tools.run(effect, scope, spec, attempt)
            return result.model_dump(mode="json")

        return _parsed(EffectResult, self.host.step(scope, body))

    def agent(self, effect: RunAgent) -> Awaitable[EffectResult]:
        """The sub-agent's own task: its steps are nested tasks under its path."""
        scope = child_scope(self.scope, effect.effect_id)

        async def body(attempt: int) -> JsonValue:
            segment = self.host.segment[scope.thread_id]
            try:
                result = await self.host.agents.run(
                    effect, scope, attempt, segment=segment, context=self.context
                )
            except GraphInterrupt:
                # The step ends this segment suspended. Its own questions are
                # those asked by its own steps; a pause below it owns none.
                asked = self.host.asked[scope.thread_id].values()
                own = [
                    _request(i)
                    for i in asked
                    if _request(i).scope.path[:-1] == scope.path
                ]
                ids = [r.approval_id for r in sorted(own, key=_order)]
                self.host.events.subagent_suspended(scope, segment, ids)
                raise
            return result.model_dump(mode="json")

        return _parsed(EffectResult, self.host.step(scope, body))

    def ask(self, effects: list[AskHuman]) -> Awaitable[list[EffectResult]]:
        """One task per question, so each is its own interrupt with its own id."""
        return _joined([self._ask(effect) for effect in effects])

    def _ask(self, effect: AskHuman) -> Awaitable[EffectResult]:
        scope = child_scope(self.scope, effect.effect_id)
        asked = self.host.asked[scope.thread_id]
        received = self.host.received.get(scope.thread_id, {})
        observers = self.host.observers

        async def stamp() -> JsonValue:
            return self.desk.stamp(effect, time.time()).model_dump(mode="json")

        async def body(attempt: int) -> JsonValue:
            watch = EffectContext.at(scope, attempt)
            observers.effect_started(watch, effect)
            # A saved nested task, so `expires_at` is stamped once, at first emission.
            emitted = AskHuman.model_validate(
                await _task((*scope.path, "stamp"), stamp)
            )
            request = emitted.request.model_dump(mode="json")
            answer: Decision | None = None
            # The store answers first; an untyped answer leaves the question open.
            arrived = received.get(emitted.request.approval_id)
            while (
                result := self.desk.settle(emitted, answer, arrived or time.time())
            ) is None:
                try:
                    answer = interrupt(request, response_schema=_Answer)
                except GraphInterrupt as pause:
                    asked.update((i.id, i) for i in pause.args[0])
                    observers.human_requested(watch, emitted.request)
                    raise
                except ValidationError as error:
                    if not is_invalid_resume(error):
                        raise
                    answer = None  # rejected; asked again under the same id
            report_settled(observers, watch, emitted, result)
            return result.model_dump(mode="json")

        return _parsed(EffectResult, self.host.step(scope, body))

    def is_control_flow(self, exc: BaseException) -> bool:
        return isinstance(exc, GraphBubbleUp)


class _SyncSaver(SqliteSaver):
    """LangGraph's SQLite saver, writing inside the async calls instead of awaiting.

    LangGraph submits each save as a background task it starts eagerly, so with
    this saver the row is committed before the submit returns: a finished
    task's result before its caller resumes, the input checkpoint before the
    entrypoint runs. SQLite writes here are small and local.
    """

    async def aget_tuple(self, config: Any) -> CheckpointTuple | None:
        return self.get_tuple(config)

    async def alist(
        self,
        config: Any,
        *,
        filter: dict[str, Any] | None = None,
        before: Any = None,
        limit: int | None = None,
    ) -> AsyncIterator[CheckpointTuple]:
        for item in self.list(config, filter=filter, before=before, limit=limit):
            yield item

    async def aput(
        self,
        config: Any,
        checkpoint: Checkpoint,
        metadata: CheckpointMetadata,
        new_versions: ChannelVersions,
    ) -> Any:
        return self.put(config, checkpoint, metadata, new_versions)

    async def aput_writes(
        self,
        config: Any,
        writes: Sequence[tuple[str, Any]],
        task_id: str,
        task_path: str = "",
    ) -> None:
        self.put_writes(config, writes, task_id, task_path)

    async def adelete_thread(self, thread_id: str) -> None:
        self.delete_thread(thread_id)


class _Fence:
    """At most one live execution per thread: an exclusive `flock` per thread.

    Held from before the thread's state is read until `start`/`resume` returns,
    by which time LangGraph has joined every task it started. The OS drops the
    lock only when its file is closed, which happens on return or when the
    process is gone, never on a timeout, so no replay can overlap a process
    that is slow or stopped but alive. SQLite needs a local disk, so every
    process that can open the database can see these locks.
    """

    def __init__(self, database: Path):
        self.folder = database.with_name(database.name + ".threads")

    @contextmanager
    def hold(self, thread_id: str) -> Generator[None]:
        self.folder.mkdir(exist_ok=True)
        name = sha256(thread_id.encode()).hexdigest() + ".lock"
        # Each open is its own lock owner, so a second call in this process conflicts too.
        fd = os.open(self.folder / name, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise ThreadBusy(f"Thread {thread_id!r} is running elsewhere") from None
            yield
        finally:
            os.close(fd)  # releases the lock


class _Segments:
    """The segment a thread's current run is in: one per `start`/`resume` call.

    A pause ends a segment, and so does a kill (the AG-UI run it streamed stays
    open); either way the next call is the next segment.
    """

    def __init__(self, database: Path):
        self.database = database
        with closing(connect(database)) as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS langgraph_segments"
                " (thread_id TEXT PRIMARY KEY, segment INTEGER NOT NULL)"
            )

    def first(self, thread_id: str) -> int:
        return self._run(thread_id, "0")

    def next(self, thread_id: str) -> int:
        return self._run(thread_id, "segment + 1")

    def _run(self, thread_id: str, update: Literal["0", "segment + 1"]) -> int:
        with closing(connect(self.database)) as db:
            (segment,) = db.execute(
                "INSERT INTO langgraph_segments VALUES (?, 0) ON CONFLICT (thread_id)"
                " DO UPDATE SET segment = " + update + " RETURNING segment",
                (thread_id,),
            ).fetchone()
        return segment


class _Stamps(StampLog):
    """The stamps each thread's latest run recorded, saved by the version steps
    and by an accepted resume (K9). The latest run is noted before it is invoked:
    a run killed before its first checkpoint can't be resumed, and the next start
    notes its own."""

    def __init__(self, database: Path):
        self.database = database
        with closing(connect(database)) as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS langgraph_runs (thread_id TEXT PRIMARY KEY,"
                " run_id TEXT NOT NULL, waiting TEXT NOT NULL DEFAULT '[]')"
            )
            db.execute(
                "CREATE TABLE IF NOT EXISTS langgraph_stamps (thread_id TEXT NOT NULL,"
                " run_id TEXT NOT NULL, path TEXT NOT NULL, idx INTEGER NOT NULL,"
                " stamp TEXT NOT NULL, PRIMARY KEY (thread_id, run_id, path, idx))"
            )

    def begin(self, thread_id: str, run_id: str) -> None:
        with closing(connect(self.database)) as db:
            db.execute(
                "INSERT INTO langgraph_runs VALUES (?, ?, '[]') ON CONFLICT (thread_id)"
                " DO UPDATE SET run_id = excluded.run_id, waiting = '[]'",
                (thread_id, run_id),
            )

    def paused(self, thread_id: str, waiting: Sequence[tuple[str, ...]]) -> None:
        """The paths of the questions the thread's segment paused on; [] while a
        segment runs, so a kill leaves none."""
        with closing(connect(self.database)) as db:
            db.execute(
                "UPDATE langgraph_runs SET waiting = ? WHERE thread_id = ?",
                (json.dumps(list(waiting)), thread_id),
            )

    def waiting(self, thread_id: str) -> list[tuple[str, ...]]:
        with closing(connect(self.database)) as db:
            row = db.execute(
                "SELECT waiting FROM langgraph_runs WHERE thread_id = ?", (thread_id,)
            ).fetchone()
        return [] if row is None else [tuple(path) for path in json.loads(row[0])]

    def put(self, scope: RunScope, index: int, stamp: VersionStamp) -> None:
        with closing(connect(self.database)) as db:
            db.execute(
                "INSERT INTO langgraph_stamps VALUES (?, ?, ?, ?, ?) ON CONFLICT"
                " (thread_id, run_id, path, idx) DO UPDATE SET stamp = excluded.stamp",
                (
                    scope.thread_id,
                    scope.run_id,
                    json.dumps(scope.path),
                    index,
                    stamp.model_dump_json(),
                ),
            )

    def latest(self, thread_id: str) -> tuple[str, Stamped] | None:
        with closing(connect(self.database)) as db:
            run = db.execute(
                "SELECT run_id FROM langgraph_runs WHERE thread_id = ?", (thread_id,)
            ).fetchone()
            if run is None:
                return None
            rows = db.execute(
                "SELECT path, stamp FROM langgraph_stamps WHERE thread_id = ?"
                " AND run_id = ? ORDER BY idx",
                (thread_id, run[0]),
            ).fetchall()
        stamps: Stamped = {}
        for path, stamp in rows:
            key = tuple(json.loads(path))
            stamps.setdefault(key, []).append(VersionStamp.model_validate_json(stamp))
        return run[0], stamps


class _Answers:
    """Typed answers delivered to a thread's open questions, with their arrival time.

    Saved before the run continues and replayed by every later resume until
    their question closes; LangGraph keeps a resume value only in memory.
    """

    def __init__(self, database: Path):
        self.database = database
        with closing(connect(database)) as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS langgraph_answers (thread_id TEXT NOT NULL,"
                " approval_id TEXT NOT NULL, answer TEXT NOT NULL, received_at REAL"
                " NOT NULL, PRIMARY KEY (thread_id, approval_id))"
            )

    def deliver(
        self,
        thread_id: str,
        open_ids: Mapping[str, str],
        given: Mapping[str, object],
        now: float,
    ) -> dict[str, tuple[JsonValue, float]]:
        """Save `given`'s typed answers; every saved answer to a question still open."""
        typed = []
        for approval_id, answer in given.items():
            try:
                decision = _Answer.model_validate(_wire(answer))
            except ValidationError:
                continue  # sent on as is, for the response schema to reject
            typed.append((thread_id, approval_id, decision.model_dump_json(), now))
        with closing(connect(self.database)) as db:
            db.isolation_level = "DEFERRED"  # one transaction
            with db:
                db.executemany(
                    "INSERT INTO langgraph_answers VALUES (?, ?, ?, ?) ON CONFLICT"
                    " (thread_id, approval_id) DO UPDATE SET answer = excluded.answer,"
                    " received_at = excluded.received_at",
                    typed,
                )
                rows = db.execute(
                    "SELECT approval_id, answer, received_at FROM langgraph_answers"
                    " WHERE thread_id = ?",
                    (thread_id,),
                ).fetchall()
                closed = [(thread_id, a) for a, _, _ in rows if a not in open_ids]
                db.executemany(
                    "DELETE FROM langgraph_answers WHERE thread_id = ? AND approval_id = ?",
                    closed,
                )
        return {
            approval_id: (json.loads(answer), at)
            for approval_id, answer, at in rows
            if approval_id in open_ids
        }


async def _drained[T](work: Coroutine[Any, Any, T]) -> T:
    """Run `work` to its end even if the caller is cancelled, then re-raise.

    Cancelling can't stop a step whose work runs in a thread, so the thread's
    lock stays held, and the run goes on, until every step has stopped (K10
    brings real cancellation in M2).
    """
    run = asyncio.ensure_future(work)
    try:
        return await asyncio.shield(run)
    except asyncio.CancelledError:
        while not run.done():
            with suppress(asyncio.CancelledError):
                await asyncio.shield(run)
        if not run.cancelled():
            run.exception()  # retrieved: the caller asked for cancellation instead
        raise


def _task(path: tuple[str, ...], body: Callable[[], Awaitable[JsonValue]]):
    """Call `body` as a task named by its effect path, now, in the caller's order.

    LangGraph finds a saved result by the caller's task, the call's position
    and its name; with the path in the name, a call that came out of order
    runs again rather than receive another step's result.
    """
    # `:` and `|` separate LangGraph's namespaces, so they can't be in a name.
    name = "/".join(path).replace(":", "@").replace("|", "!")
    return task(name=name)(body)()


async def _kept(scope: RunScope, outcome: JsonValue) -> JsonValue:
    """Save a model step's outcome in a nested task before events about it are written.

    A model step killed after writing events runs again; this task then returns
    the outcome saved first, so the brain folds what the stream already shows (C5).
    """

    async def first() -> JsonValue:
        return outcome

    return await _task((*scope.path, "outcome"), first)


async def _model_result(pending: Awaitable[Any]) -> ModelResult:
    value = await pending
    if "failure" in value:
        raise ModelFailure(value["failure"], value["message"])
    return ModelResult.model_validate(value)


async def _parsed[M: BaseModel](model: type[M], pending: Awaitable[Any]) -> M:
    return model.model_validate(await pending)


async def _joined(pending: list[Awaitable[EffectResult]]) -> list[EffectResult]:
    """Every question settles or pauses before any outcome propagates (C2)."""
    outcomes = await asyncio.gather(*pending, return_exceptions=True)
    failures = [o for o in outcomes if isinstance(o, BaseException)]
    if failures:
        raise next(
            (f for f in failures if not isinstance(f, GraphBubbleUp)), failures[0]
        )
    return [o for o in outcomes if isinstance(o, EffectResult)]


def _config(thread_id: str) -> Any:
    return {"configurable": {"thread_id": thread_id}}


def _request(pause: Interrupt) -> ApprovalRequest:
    return ApprovalRequest.model_validate(pause.value)


def _wire(answer: object) -> object:
    """A typed answer as JSON for the checkpoint; anything else as sent, to be rejected."""
    return answer.model_dump(mode="json") if isinstance(answer, BaseModel) else answer


def _order(request: ApprovalRequest) -> list[str | int]:
    """Positional order of approval ids: `tool:0.2` before `tool:0.10`."""
    parts = re.split(r"(\d+)", request.approval_id)
    return [int(part) if part.isdigit() else part for part in parts]
