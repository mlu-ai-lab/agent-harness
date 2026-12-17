"""The kernel loop run durably on LangGraph's functional API (R1).

The only module that imports LangGraph (invariant 1). `database` picks the
backend (ADR 0046): a `postgresql://` URL is a Postgres database, whose schema
the URL's `search_path` option names, with LangGraph's `PostgresSaver`;
anything else is a SQLite file, with its `SqliteSaver`. The host's own tables
(stamp log, segments, answers) are stores in `contract/runs.py`, built on the
same backend, so this module keeps no SQL of its own. The run is one entrypoint
whose input (thread, run id, agent, task, cost cap, run context, trace id) is
the first checkpoint. Every step is its own `@task`, named by its effect path
and called in the kernel's listed order: model and tool calls, sub-agents
(invariant 5), each question, and each agent's pin step at `<agent path>/pin`
(C3) and version step right after it at `<agent path>/version` (K9). A task's
first action counts its attempt (ADR 0009). No task has a retry policy
(invariant 13), and every invoke passes `durability="sync"`.

Three things LangGraph doesn't give on its own, and how this module adds them:

- Saves before the next step. LangGraph hands each finished task's writes, and
  the input checkpoint, to a background task, so a kill right after a step can
  lose its result, and a kill in the first step can lose the run id. Either
  saver here is LangGraph's sync one, writing inside those calls, which
  LangGraph starts eagerly, so a step's result is committed before its caller
  sees it: one SQLite transaction, or one synced Postgres pipeline.
- One pause for every open question. Only the entrypoint's own interrupt
  reaches the thread's state, so the entrypoint re-raises one interrupt that
  carries every question asked in this invocation, sub-agents' included (C2).
- One live execution per thread, held for the whole of `start` or `resume`; a
  second caller, in this process or another, gets `ThreadBusy`. `_execution`
  takes the thread's fence (`ThreadLock.acquire`) and runs the execution
  inside it, so every write it makes, to a store or a checkpoint, checks the
  fence's token in that write's transaction (C6, ADR 0060). On SQLite the lock
  is an exclusive `flock` per thread, which the kernel releases only when the
  holder returns or its process is gone, so a process that looks dead but
  still runs is never overlapped by a replay. On Postgres it is a session
  advisory lock on a connection held for the execution, which the server also
  drops if that connection drops while the holder runs on; the next acquire
  bumps the token, and the stale holder's next write raises `StaleFence`.

UI events (C5): each `start`/`resume` call is one segment, one AG-UI run
`<run_id>.<segment>`. The entrypoint writes RUN_STARTED once the run id is saved
(it is the saved input), and RUN_FINISHED with the result, or with every open
interrupt when it pauses. A sub-agent's step writes SUBAGENT_STARTED in each
segment it runs in and SUBAGENT_FINISHED (suspended) when it pauses there.
Everything else is written by the kernel's step bodies; replayed saved steps
write nothing, and a step that re-runs writes keys that are already stored.
"""

import asyncio
import logging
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
from contextlib import AbstractContextManager, closing, contextmanager, suppress
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, Protocol, cast
from uuid import uuid4

from langgraph.checkpoint.base import (
    BaseCheckpointSaver,
    ChannelVersions,
    Checkpoint,
    CheckpointMetadata,
    CheckpointTuple,
)
from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.errors import GraphBubbleUp, GraphInterrupt, is_invalid_resume
from langgraph.func import entrypoint, task
from langgraph.pregel import Pregel
from langgraph.types import Command, Interrupt, StateSnapshot, interrupt
from pydantic import BaseModel, JsonValue, ValidationError

from contract.attempts import AttemptStore
from contract.fence import ThreadBusy, fenced, in_force
from contract.leases import LeasedFence, QueuedAnswers, QueuedStart
from contract.migrations import SCHEMA_SETUP
from contract.pinning import Pinner
from contract.runs import Answer, StampLog
from contract.sqlite import connect
from contract.sqlite import fenced_transaction as sqlite_fenced
from kernel.agent import Agent, Registry, run_cap
from kernel.approval import approval_of
from kernel.charges import ChargedFailure, model_failure, model_result
from kernel.context import CredentialResolver, RunContext
from kernel.effects import (
    AgentResult,
    ApprovalRequest,
    AskHuman,
    CallLLM,
    CallTool,
    Choice,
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
from kernel.subagents import Tally
from ports.postgres import Pool, PostgresThreadLock, one_at_a_time
from ports.postgres import fenced_transaction as postgres_fenced
from runtimes.wiring import (
    AgentRuntime,
    Backend,
    HostBase,
    derived_trace_id,
    new_trace_id,
)

__all__ = ["LangGraphHost", "ThreadBusy"]

_log = logging.getLogger(__name__)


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
        pool: Pool | None = None,
    ):
        """`pool`: the server's shared Postgres pool (#110, ADR 0085), for every
        store, the thread lock and the checkpointer; None opens connections
        from the URL."""
        if database is None:
            raise ValueError("LangGraphHost needs a database: a SQLite file or a URL")
        self.backend = backend = Backend(database, pool=pool)
        _checkpoints(backend.database, pool)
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
            versions=backend.stamps,
            credentials=credentials,
            marks=backend.marks.mark,
        )
        self.database = backend.database

    async def start(
        self,
        thread_id: str,
        agent: str,
        task: str,
        *,
        max_cost_usd: float | None = None,
        context: RunContext | None = None,
        timeout_s: float | None = None,
    ) -> RunStatus:
        """Start a new run; refused while the thread's run is paused or was killed.

        A killed run may have side effects in flight under its run id, so it is
        resumed, never silently replaced. A run that raised is over (K2).
        """
        context = context or RunContext()
        self._validate_start(agent, max_cost_usd, timeout_s, context)
        return await _drained(
            self._start(thread_id, agent, task, max_cost_usd, context)
        )

    def _validate_start(
        self, agent: str, cap: float | None, timeout: float | None, context: RunContext
    ) -> None:
        if timeout is not None:
            raise NotImplementedError("#177: Host.start(timeout_s) (K10)")
        run_cap(cap, context)
        self.registry.agents[agent]

    def _validate_submission(self, thread_id: str, request: QueuedStart) -> int | None:
        self._validate_start(
            request.agent, request.max_cost_usd, request.timeout_s, request.context
        )
        token = self._queue_revision(thread_id)
        state, _ = self._queued_state(thread_id)
        _can_start(thread_id, state)
        return token

    def _prepare_answers(
        self,
        thread_id: str,
        answers: Mapping[str, Decision | Choice],
        received_at: float,
    ) -> tuple[str, str, QueuedAnswers, int | None]:
        _validate_answers(answers)
        token = self._queue_revision(thread_id)
        state, start = self._queued_state(thread_id)
        if not state.interrupts or start is None or "code_version" not in start:
            raise RuntimeError(f"Thread {thread_id!r} has no paused worker run")
        ids = _approval_ids(state)
        request = QueuedAnswers(
            answers={key: value for key, value in answers.items() if key in ids},
            open_ids=frozenset(ids),
            received_at=received_at,
        )
        return start["run_id"], start["code_version"], request, token

    def _queue_revision(self, thread_id: str) -> int | None:
        threads = self.backend.threads
        if not isinstance(threads, PostgresThreadLock):
            raise ValueError("Worker execution requires a Postgres host")
        return threads._current_token(thread_id)

    def _queued_state(
        self, thread_id: str
    ) -> tuple[StateSnapshot, dict[str, Any] | None]:
        if not isinstance(self.database, str):
            raise ValueError("Worker execution requires a Postgres host")
        config = _config(thread_id)
        with _saver(self.database, self.backend.pool) as saver:
            graph = self._graph(saver)
            state = graph.get_state(config)
            saved = saver.get_tuple(state.config) if state.next else None
            # The functional entrypoint's pending work keeps its input channel
            # until it returns. A finished entrypoint has its run id in output.
            start = (
                None
                if saved is None
                else saved.checkpoint["channel_values"].get(graph.input_channels)
            )
            return state, start

    def _queued_action(
        self, fence: LeasedFence
    ) -> Literal["start", "resume", "release"]:
        """Pick start, resume or release from the durable checkpoint."""
        fence.check_active()
        lease = fence.lease
        request = lease._request
        state, start = self._queued_state(lease.thread_id)
        if (
            not state.next
            and isinstance(state.values, dict)
            and state.values.get("run_id") == lease.run_id
        ):
            return "release"
        if start is None or start.get("run_id") != lease.run_id:
            if isinstance(request, QueuedStart) and (not state.next or _raised(state)):
                return "start"
            return "release"
        if _raised(state):
            return "release"
        if state.interrupts and (
            isinstance(request, QueuedStart)
            or (
                isinstance(request, QueuedAnswers)
                and request.open_ids != _approval_ids(state).keys()
            )
        ):
            # A crash can land after the interrupt checkpoint but before the
            # host saves its waiting paths or the worker releases the lease.
            self.backend.stamps.paused(
                lease.thread_id, [_request(i).scope.path for i in state.interrupts]
            )
            return "release"
        return "resume"

    async def fork(self, thread_id: str, *, from_step: int) -> RunStatus:
        """A new run on a new thread from the first `from_step` turns (LangGraph time travel: the checkpoint after turn `from_step`, copied into the new thread)."""
        raise NotImplementedError("#51: Host.fork (S8)")

    async def resume(
        self,
        thread_id: str,
        answers: Mapping[str, Decision | Choice],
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
        _validate_answers(answers)
        decisions = cast(Mapping[str, Decision], answers)
        return await _drained(self._resume(thread_id, decisions, accept_new_version))

    async def _start(
        self,
        thread_id: str,
        agent: str,
        task: str,
        max_cost_usd: float | None,
        context: RunContext,
    ) -> RunStatus:
        with self._execution(thread_id) as graph:
            _can_start(thread_id, await graph.aget_state(_config(thread_id)))
            fence = in_force()
            run = {
                "thread_id": thread_id,
                "run_id": fence.lease.run_id
                if isinstance(fence, LeasedFence)
                else str(uuid4()),
                "agent": agent,
                "task": task,
                "max_cost_usd": max_cost_usd,  # read back on every resume (K11)
                # Read back on every resume, never re-supplied; only the
                # credentials handle, never a secret (K6).
                "context": context.model_dump(mode="json"),
                # The run's trace, read back on every resume, in any process (P4).
                "trace_id": new_trace_id(),
            }
            if isinstance(fence, LeasedFence):
                run["code_version"] = fence.code_version
            self.versions.begin(thread_id, run["run_id"])
            return await self._invoke(
                graph,
                thread_id,
                run,
                _Execution(segment=self.backend.segments.first(thread_id)),
            )

    async def _resume(
        self, thread_id: str, answers: Mapping[str, Decision], accept: bool
    ) -> RunStatus:
        with self._execution(thread_id) as graph:
            state = await graph.aget_state(_config(thread_id))
            if not state.next or _raised(state):
                # Nothing left, or a run that raised: replaying won't fix it (K2).
                raise RuntimeError(f"Thread {thread_id!r} has no run to resume")
            # A killed segment leaves its answered questions in the saved state,
            # so only a pause this host saw end its segment names who waits.
            self._resumed(thread_id, self.backend.stamps.waiting(thread_id), accept)
            ids = _approval_ids(state)
            given = {key: value for key, value in answers.items() if key in ids}
            fence = in_force()
            request = fence.lease._request if isinstance(fence, LeasedFence) else None
            received_at = (
                request.received_at
                if isinstance(request, QueuedAnswers)
                else time.time()
            )
            saved = self.backend.answers.deliver(thread_id, ids, given, received_at)
            resume = {ids[key]: _wire(value) for key, value in given.items()}
            resume |= {ids[key]: answer for key, (answer, _) in saved.items()}
            return await self._invoke(
                graph,
                thread_id,
                Command(resume=resume),
                _Execution(
                    segment=self.backend.segments.next(thread_id),
                    received={key: at for key, (_, at) in saved.items()},
                    asked_before=frozenset(ids),
                ),
            )

    async def _invoke(
        self, graph: Pregel, thread_id: str, input: object, execution: _Execution
    ) -> RunStatus:
        """One segment: observers see it start and end with its status."""
        config = _config(thread_id)
        segment = execution.segment
        token = _execution_state.set(execution)
        try:
            self.backend.stamps.paused(
                thread_id, []
            )  # until this segment ends in a pause
            try:
                output = await graph.ainvoke(input, config, durability="sync")
            except Exception as error:
                await self._report_raised(graph, config, execution, error)
                raise
            state = await graph.aget_state(config)
            status: RunStatus
            if state.interrupts:
                requests = [_request(i) for i in state.interrupts]
                status = Paused(
                    run_id=requests[0].scope.run_id,
                    segment=segment,
                    requests=requests,
                    usage=execution.tally.usage,
                )
                self.backend.stamps.paused(thread_id, [r.scope.path for r in requests])
            else:
                status = Finished(
                    run_id=output["run_id"],
                    result=AgentResult.model_validate(output["result"]),
                )
            assert execution.run is not None  # set by the entrypoint, which ran
            self.observers.run_finished(execution.run, status)
            return status
        finally:
            _execution_state.reset(token)

    async def _report_raised(
        self, graph: Pregel, config: Any, execution: _Execution, error: Exception
    ) -> None:
        """Tell observers the run raised, if its saved state says so (K2): a
        segment that failed without saving its error (a lost fence) may still
        be resumed, so it ends like a kill, with nothing reported."""
        if execution.run is None:
            return  # raised before the run started
        try:
            over = _raised(await graph.aget_state(config))
        except Exception:
            _log.warning("can't read whether %s raised", config, exc_info=True)
            return
        if over:
            self.observers.run_raised(execution.run, type(error).__name__, str(error))

    @contextmanager
    def _execution(self, thread_id: str) -> Generator[Pregel]:
        """One execution of the thread: the one place it takes the thread's
        fence and opens its saver, both held until `start` or `resume` returns.

        The execution runs inside the fence (`fenced`), so every write it and
        the tasks LangGraph starts for it make, to the host's stores, the
        kernel's and the saver, checks the fence's token (C6).
        """
        lease = in_force()
        if (
            isinstance(lease, LeasedFence)
            and lease.thread_id == thread_id
            and not lease._entered
        ):
            lease.check_active()
            # Only the worker's invocation borrows this fence. A nested direct
            # call on the same thread still goes through the thread lock.
            lease._entered = True
            with _saver(self.backend.database, self.backend.pool) as saver:
                yield self._graph(saver)
            return
        threads = self.backend.threads
        fence = threads.acquire(thread_id)
        try:
            with (
                fenced(fence),
                _saver(self.backend.database, self.backend.pool) as saver,
            ):
                yield self._graph(saver)
        finally:
            threads.release(fence)

    def _graph(self, saver: BaseCheckpointSaver) -> Pregel:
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
            fence = in_force()
            if fence is not None:
                fence.check_active()
            execution = _execution_state.get()
            execution.run = run
            # A run saved before #101 has no trace id: one from its run id.
            execution.trace_id = start.get("trace_id") or derived_trace_id(scope.run_id)
            self.observers.run_started(run)  # once per segment, as RUN_STARTED
            self.observers.run_input(run, start["task"], start.get("max_cost_usd"))
            segment = execution.segment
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
                    tally=execution.tally,
                )
            except GraphInterrupt:
                # Only this interrupt reaches the thread's state, so it carries
                # every open question, parallel sub-agents' included (C2).
                asked = sorted(
                    execution.asked.values(),
                    key=lambda i: _order(_request(i)),
                )
                if asked:  # the segment ends in a pause: one interrupt per question
                    requests = [_request(i) for i in asked]
                    self.events.run_paused(scope, segment, requests)
                raise GraphInterrupt(tuple(asked)) from None
            self.events.run_finished(scope, segment, result)
            return {"run_id": scope.run_id, "result": result.model_dump(mode="json")}

        return run

    def _trace_id(self, scope: RunScope) -> str:
        return _execution_state.get().trace_id or derived_trace_id(scope.run_id)

    def _runtime(self, agent: Agent, scope: RunScope, context: RunContext) -> _Runtime:
        return _Runtime(self, agent, scope, context)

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
            fence = in_force()
            if fence is not None:
                fence.check_active()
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
                # failure without calling the model again (K5), with the charge
                # for the calls it lost to kills, if any (ADR 0062).
                saved = {"failure": failure.kind, "message": str(failure)}
                if isinstance(failure, ChargedFailure):
                    saved |= failure.saved()
                return saved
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
            execution = _execution_state.get()
            segment = execution.segment
            try:
                result = await self.host.agents.run(
                    effect,
                    scope,
                    attempt,
                    segment=segment,
                    context=self.context,
                    tally=execution.tally,
                )
            except GraphInterrupt:
                # The step ends this segment suspended. Its own questions are
                # those asked by its own steps; a pause below it owns none.
                asked = execution.asked.values()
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
        execution = _execution_state.get()
        asked, received = execution.asked, execution.received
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
            arrived = received.get(approval_of(emitted.request).approval_id)
            while (
                result := self.desk.settle(emitted, answer, arrived or time.time())
            ) is None:
                try:
                    answer = interrupt(request, response_schema=Answer)
                except GraphInterrupt as pause:
                    asked.update((i.id, i) for i in pause.args[0])
                    asking = approval_of(emitted.request)
                    observers.human_requested(watch, asking)
                    if asking.approval_id not in execution.asked_before:
                        at = self.desk.asked_at(asking)
                        observers.human_asked(watch, asking, at)
                    raise
                except ValidationError as error:
                    if not is_invalid_resume(error):
                        raise
                    answer = None  # rejected; asked again under the same id
            report_settled(observers, watch, emitted, result, arrived)
            return result.model_dump(mode="json")

        return _parsed(EffectResult, self.host.step(scope, body))

    def is_control_flow(self, exc: BaseException) -> bool:
        return isinstance(exc, GraphBubbleUp)


class _SavesNow(BaseCheckpointSaver):
    """A sync saver whose async calls write inside the call instead of awaiting.

    LangGraph submits each save as a background task it starts eagerly, so with
    this saver the row is committed before the submit returns: a finished
    task's result before its caller resumes, the input checkpoint before the
    entrypoint runs. The writes are small, and each execution has its own saver
    on its own connection, or on the shared pool.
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


class _SQLiteSaver(_SavesNow, SqliteSaver):
    """LangGraph's SQLite saver; each save is one transaction, committed before
    `put` or `put_writes` returns, that first checks the fence in force (C6)."""

    @contextmanager
    def cursor(self, transaction: bool = True) -> Generator[Any]:
        # The fenced transaction is the save's only one: LangGraph's own commit
        # is skipped, and the connection stays in autocommit (`connect`).
        with super().cursor(transaction=False) as cursor:
            if not transaction:  # a read
                yield cursor
                return
            with sqlite_fenced(self.conn):
                yield cursor


class _PostgresSaver(_SavesNow, PostgresSaver):
    """LangGraph's Postgres saver on one autocommit connection or the shared
    pool; each save is one transaction, committed before `put` or `put_writes`
    returns, that first checks the fence in force (C6).

    LangGraph runs a save as one pipeline; a pipeline can't read the token and
    decide before its writes, so a save runs as LangGraph's own fallback for a
    connection without pipelines does: a transaction on a plain cursor.
    """

    @contextmanager
    def _cursor(self, *, pipeline: bool = False) -> Generator[Any]:
        with super()._cursor() as cursor:
            if not pipeline:  # a read
                yield cursor
                return
            with postgres_fenced(cursor.connection):
                yield cursor


class _RunLog(StampLog, Protocol):
    """The stamp log, with the paths a clean pause leaves waiting (#80)."""

    def paused(self, thread_id: str, waiting: Sequence[tuple[str, ...]]) -> None:
        raise NotImplementedError

    def waiting(self, thread_id: str) -> list[tuple[str, ...]]:
        raise NotImplementedError


@dataclass
class _Execution:
    """What the invocation running a thread keeps, from `_invoke` to its end."""

    segment: int
    # When each answer delivered to this invocation arrived, by approval id.
    received: dict[str, float] = field(default_factory=dict)
    # The questions asked in this invocation, by interrupt id.
    asked: dict[str, Interrupt] = field(default_factory=dict)
    # The approval ids the last pause asked, as the saved state names them:
    # asking one again isn't a new question (P4).
    asked_before: frozenset[str] = frozenset()
    # The run this invocation replays, as its entrypoint read it.
    run: RunInfo | None = None
    trace_id: str | None = None
    # What the run has spent, counted from zero as this invocation replays it:
    # a pause reports it (ADR 0065).
    tally: Tally = field(default_factory=Tally)


_execution_state: ContextVar[_Execution] = ContextVar("langgraph_execution")


def _checkpoints(database: Path | str, pool: Pool | None = None) -> None:
    """Create LangGraph's checkpoint tables before the first save. On Postgres,
    one process at a time: two first opens of a schema would race to create them."""
    if isinstance(database, str):
        with (
            one_at_a_time(database, SCHEMA_SETUP, pool=pool),
            _postgres_saver(database, pool) as saver,
        ):
            saver.setup()


def _saver(
    database: Path | str, pool: Pool | None = None
) -> AbstractContextManager[BaseCheckpointSaver]:
    """LangGraph's saver on the host's database, for one execution."""
    if isinstance(database, str):
        return _postgres_saver(database, pool)
    return _sqlite_saver(database)


@contextmanager
def _sqlite_saver(path: Path) -> Generator[BaseCheckpointSaver]:
    with closing(connect(path)) as db:
        yield _SQLiteSaver(db)


@contextmanager
def _postgres_saver(url: str, pool: Pool | None = None) -> Generator[PostgresSaver]:
    """On the shared pool, LangGraph's own pool mode: each call takes a pooled
    connection and hands it back; otherwise one connection from the URL."""
    if pool is not None:
        # The saver asks for dict rows on each cursor it opens, so the pool's
        # tuple-row connections serve it as they are.
        yield _PostgresSaver(cast(Any, pool))
        return
    with _PostgresSaver.from_conn_string(url) as saver:
        yield saver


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


async def _kept(
    scope: RunScope, first: Callable[[], Awaitable[JsonValue]]
) -> JsonValue:
    """Run `first` as a model step's nested outcome task, saved before events
    about it are written.

    A model step killed after writing events runs again; this task then returns
    the outcome saved first without running `first`, so the brain folds what the
    stream already shows (C5).
    """
    return await _task((*scope.path, "outcome"), first)


async def _model_result(pending: Awaitable[Any]) -> ModelResult:
    value = await pending
    if "failure" in value:
        raise model_failure(value["failure"], value["message"], value)
    return model_result(value)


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


def _raised(state: StateSnapshot) -> bool:
    """The run raised and saved its error: replaying won't fix it (K2)."""
    return any(task.error for task in state.tasks)


def _can_start(thread_id: str, state: StateSnapshot) -> None:
    if state.interrupts:
        raise RuntimeError(f"Thread {thread_id!r} has a paused run: resume it")
    if state.next and not _raised(state):
        raise RuntimeError(f"Thread {thread_id!r} has an unfinished run: resume it")


def _approval_ids(state: StateSnapshot) -> dict[str, str]:
    return {_request(i).approval_id: i.id for i in state.interrupts}


def _validate_answers(answers: Mapping[str, Decision | Choice]) -> None:
    if any(isinstance(answer, Choice) for answer in answers.values()):
        raise NotImplementedError("#132: resume with a Choice (F9)")


def _request(pause: Interrupt) -> ApprovalRequest:
    return ApprovalRequest.model_validate(pause.value)


def _wire(answer: object) -> object:
    """A typed answer as JSON for the checkpoint; anything else as sent, to be rejected."""
    return answer.model_dump(mode="json") if isinstance(answer, BaseModel) else answer


def _order(request: ApprovalRequest) -> list[str | int]:
    """Positional order of approval ids: `tool:0.2` before `tool:0.10`."""
    parts = re.split(r"(\d+)", request.approval_id)
    return [int(part) if part.isdigit() else part for part in parts]
