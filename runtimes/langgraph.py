"""The kernel loop run durably on LangGraph's functional API (R1).

The only module that imports LangGraph (invariant 1). `database` picks the
backend (ADR 0046): a `postgresql://` URL is a Postgres database, whose schema
the URL's `search_path` option names, with LangGraph's `PostgresSaver`;
anything else is a SQLite file, with its `SqliteSaver`. The host's own tables
(stamp log, segments, answers) are stores in `contract/runs.py`, built on the
same backend, so this module keeps no SQL of its own. The run is one entrypoint
whose input (thread, run id, agent, task, cost cap, run context, trace id) is
the first checkpoint. A done run's output, the entrypoint's per-thread
memory, also carries its root's final state; the thread's next run of the same
agent and actor reads it under the fence and saves it in its own input, so it
goes on from that state on every resume and replay (ADR 0095). Every step is its own `@task`, named by its effect path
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
  A worker's run (S7, ADR 0106) holds the thread by its lease instead: inside
  `leased(lease)` the execution takes no lock and runs under the lease's token,
  which the claim bumped as an acquire does, and `resume` continues the leased
  run, starting it from its queued request (`queue`) under the run id `submit`
  returned when it has no saved input yet.

A fork (S8, ADR 0122) is LangGraph time travel into a new thread. A run's
steps are tasks of its entrypoint, so every one is saved as a pending write of
the one checkpoint that holds the run's input, keyed by a task id LangGraph
derives from that checkpoint's id, the task's name (its effect path) and its
position among its caller's calls, never from the thread. The fork's first
checkpoint takes the source's checkpoint id, with the fork's own input (a new
thread and run id, a new trace id, the source's agent, task, cap, run context
and continued state, and where it came from), so the fork's tasks get the
source's task ids position for position. A task of a reused step (a model call,
tool call, sub-agent or question of turns 1 to k, at any depth) returns the
source's saved result for its own task id, which LangGraph saves in the fork:
nothing is called again, whatever the current code would now send. Only the
ids saved when the fork began are served, read from the source on every
execution, so a later resume of the source changes no fork. Every other task
runs live on the current code in the fork's run scope: the pin and version
steps (a new pin and stamp), turns after k, and in a turn whose batch paused,
its open questions (asked again) and the calls waiting on them. A root model
call of a reused turn the source never saved raises `ForkDiverged`.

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
from contextvars import Context
from copy import copy
from dataclasses import dataclass, field, replace
from functools import cached_property, partial
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol, cast
from uuid import uuid4

from pydantic import BaseModel, JsonValue, TypeAdapter, ValidationError

from contract.agent import run_cap
from contract.attempts import AttemptStore
from contract.charges import (
    SaveOutcome,
    saved_model_failure,
    saved_model_result,
)
from contract.client_tools import (
    ClientCall,
    ClientTool,
    bind_client_tools,
    client_tools,
)
from contract.erasure import Eraser, EraseStore, contains_code, erasure_key
from contract.events import event_key, tool_call_id
from contract.extras import extra_imports
from contract.fence import Fence, ThreadBusy, fenced
from contract.forks import (
    ForkDiverged,
    ForkPrincipal,
    ForkSource,
    check_fork_access,
    check_step,
    reusable,
    root_model_call,
    turn,
    turns,
)
from contract.leases import LeaseStore, NoWorker, deployment_version, held, settle_pause
from contract.migrations import SCHEMA_SETUP
from contract.observer import Observer, RunInfo, report_settled
from contract.pinning import Pinner
from contract.run_input import RunTask
from contract.runs import (
    Answer,
    Carried,
    ChoiceAnswer,
    PauseAnswers,
    PauseChanged,
    RunRequest,
    StampLog,
    Tally,
    carried,
    previous_state,
)
from contract.sandbox import SandboxUnavailable
from contract.spend import SpendGuard, SpendStep
from contract.sqlite import connect
from contract.sqlite import fenced_transaction as sqlite_fenced
from contract.start_keys import StartKey
from kernel.agent import Agent, Registry
from kernel.approval import request_id
from kernel.context import CredentialResolver, RunContext
from kernel.control import Boundary, InputKind, StopReason, run_timeout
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
    Question,
    RunAgent,
    ToolCall,
    ToolFailure,
)
from kernel.ids import RunScope, child_scope, idempotency_key
from kernel.observer import EffectContext
from kernel.ports import (
    ArgsValidator,
    EventSink,
    Finished,
    Host,
    HumanPort,
    ModelPort,
    ModelResult,
    NoActiveRun,
    Paused,
    RunStatus,
    ToolContext,
    ToolPort,
)
from ports.postgres import PostgresLeaseStore, PostgresRunRequests, one_at_a_time
from ports.postgres import fenced_transaction as postgres_fenced
from runtimes.client_tools import ClientTools
from runtimes.wiring import (
    AgentRuntime,
    Backend,
    ForkBoundaries,
    HostBase,
    derived_trace_id,
    forked,
    new_trace_id,
)

with extra_imports("langgraph"):
    from langgraph.checkpoint.base import (
        BaseCheckpointSaver,
        ChannelVersions,
        Checkpoint,
        CheckpointMetadata,
        CheckpointTuple,
    )
    from langgraph.checkpoint.sqlite import SqliteSaver
    from langgraph.config import get_config
    from langgraph.constants import START
    from langgraph.errors import GraphBubbleUp, GraphInterrupt, is_invalid_resume
    from langgraph.func import entrypoint, task
    from langgraph.pregel import Pregel
    from langgraph.types import Command, Interrupt, StateSnapshot, interrupt

if TYPE_CHECKING:
    from langgraph.checkpoint.postgres import PostgresSaver

    from ports.postgres import Pool

__all__ = ["LangGraphHost", "LangGraphStores", "ThreadBusy"]

_log = logging.getLogger(__name__)

# The channel a functional-API task's result is saved under, and the one the
# entrypoint's input is read from (LangGraph's own names).
_RETURN = "__return__"
_START = "__start__"
_MODEL_OUTCOME_LAYOUT = 1
_LIVE = object()  # a fork's task that runs live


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
        spend: SpendGuard | None = None,
    ):
        """`pool`: the server's shared Postgres pool (#110, ADR 0085), for every
        store, the thread lock and the checkpointer; None opens connections
        from the URL. `spend`: spend limits across runs (F8, #223)."""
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
            versions=backend.stamps,
            credentials=credentials,
            marks=backend.marks,
            spend=spend,
            durable_model=True,
        )
        self.database = backend.database
        self.code_version = deployment_version()
        # The invocation running each thread (one, by the fence).
        self.executions: dict[str, _Execution] = {}
        self.pause_timers: dict[str, asyncio.TimerHandle] = {}

    async def start(
        self,
        thread_id: str,
        agent: str,
        task: RunTask,
        *,
        max_cost_usd: float | None = None,
        context: RunContext | None = None,
        timeout_s: float | None = None,
        fresh: bool = False,
    ) -> RunStatus:
        """Start a new run; refused while the thread's run is paused or was killed.

        A killed run may have side effects in flight under its run id, so it is
        resumed, never silently replaced. A run that raised is over (K2).
        """
        limit = run_timeout(timeout_s, self.registry.agents[agent].timeout_s)
        context = context or RunContext()
        self.backend.require_start_tenant(thread_id, context)
        self._validate_spend(context)
        run_cap(max_cost_usd, context)  # a bad cap fails before anything is saved
        return await _drained(
            self._start(
                thread_id, agent, task, max_cost_usd, context, limit, fresh=fresh
            )
        )

    async def queue(
        self,
        thread_id: str,
        agent: str,
        task: RunTask,
        *,
        code_version: str,
        max_cost_usd: float | None = None,
        context: RunContext | None = None,
        timeout_s: float | None = None,
        fresh: bool = False,
        leases: PostgresLeaseStore | None = None,
        start_key: StartKey | None = None,
    ) -> str:
        """Save a start for a worker of `code_version` to run (S7): `start`'s
        checks, then the request; returns the run id the run will have."""
        limit = run_timeout(timeout_s, self.registry.agents[agent].timeout_s)
        context = context or RunContext()
        self.backend.require_start_tenant(thread_id, context)
        self._validate_spend(context)
        run_cap(max_cost_usd, context)
        request = RunRequest(
            run_id=str(uuid4()),
            agent=agent,
            task=task,
            code_version=code_version,
            max_cost_usd=max_cost_usd,
            context=context,
            timeout_s=limit,
            fresh=fresh,
        )
        if leases is None:
            await self._check_admission(thread_id)
            self.backend.requests.put(thread_id, request)
        else:
            with leases.admission(thread_id) as admit:
                await self._check_admission(thread_id)
                admit(request, start_key)
        return request.run_id

    async def checkpoint_outcome(self, thread_id: str) -> tuple[str, str] | None:
        """Read the latest terminal checkpoint, if this thread has one."""
        with _saver(self.backend.database, self.backend.pool) as saver:
            graph = self._graph(saver)
            state = await graph.aget_state(_config(thread_id))
            if state.next and not _raised(state):
                return None
            run_id = await _saved_run(graph, state)
        if run_id is None:
            return None
        return run_id, "failed" if _raised(state) else "finished"

    async def _worker_error(
        self, graph: Pregel, state: StateSnapshot, thread_id: str
    ) -> str | None:
        requests = self.backend.requests
        if isinstance(requests, PostgresRunRequests):
            run_id = await _saved_run(graph, state)
            if run_id is not None:
                return await asyncio.to_thread(requests.worker_error, thread_id, run_id)
        return None

    async def _check_admission(self, thread_id: str) -> None:
        with _saver(self.backend.database, self.backend.pool) as saver:
            graph = self._graph(saver)
            state = await graph.aget_state(_config(thread_id))
            if (
                not state.next
                or _raised(state)
                or await self._worker_error(graph, state, thread_id)
            ):
                return
            if state.interrupts:
                raise RuntimeError(f"Thread {thread_id!r} has a paused run: answer it")
            raise RuntimeError(f"Thread {thread_id!r} has an unfinished run")

    async def deliver(
        self,
        thread_id: str,
        answers: Mapping[str, Decision | Choice],
        *,
        leases: LeaseStore | None = None,
    ) -> RunRequest:
        """Save answers to the thread's paused run and return its request.

        With a lease store, check worker presence and enqueue in the same
        transaction that saves the answers.
        """
        with _saver(self.backend.database, self.backend.pool) as saver:
            state = await self._graph(saver).aget_state(_config(thread_id))
        if not state.interrupts:
            raise RuntimeError(f"Thread {thread_id!r} has no paused run")
        pending = [(_request(i), i.id) for i in state.interrupts]
        given = {
            _delivery(request): answers[request_id(request)]
            for request, _ in pending
            if request_id(request) in answers
        }
        run_id = pending[0][0].scope.run_id
        if isinstance(answers, PauseAnswers) and (
            answers.run_id != run_id
            or not set(answers).issubset(
                request_id(question) for question, _ in pending
            )
        ):
            raise PauseChanged(f"the pause on thread {thread_id!r} has changed")
        request = await asyncio.to_thread(self.backend.requests.get, thread_id, run_id)
        if leases is None:
            if request is None:
                raise RuntimeError(f"Run {run_id!r} was not queued for a worker")
            ids = {_delivery(question): pause for question, pause in pending}
            self.backend.answers.deliver(thread_id, ids, given, time.time())
            return request

        last_step = max(turn(question.scope.path) or 1 for question, _ in pending)
        if request is None:
            raise NoWorker(thread_id, None, last_step)
        # A four-method LeaseStore wrapper can leave admission to the host.
        routing = (
            leases if isinstance(leases, PostgresLeaseStore) else self.backend.leases
        )
        if not await asyncio.to_thread(
            routing.answer,
            thread_id,
            request,
            given,
            time.time(),
            **({"after": answers.seq} if isinstance(answers, PauseAnswers) else {}),
        ):
            raise NoWorker(thread_id, request.code_version, last_step)
        return request

    async def _active_run(self, thread_id: str) -> str:
        latest = self.backend.stamps.latest(thread_id)
        if latest is None:
            raise NoActiveRun(f"Thread {thread_id!r} has no matching unfinished run")
        run_id = latest[0]
        if self.backend.inbox.state(thread_id, run_id) is None:
            # A checkpoint from before K10 can already be paused or interrupted
            # by a kill. A run that ended before the migration has no inbox.
            with _saver(self.database, self.backend.pool) as saver:
                state = await self._graph(saver).aget_state(_config(thread_id))
            if not state.next or _raised(state):
                raise NoActiveRun(f"Thread {thread_id!r} has no unfinished run")
            self.backend.inbox.begin(
                thread_id, run_id, None, paused=bool(state.interrupts), configure=False
            )
        return run_id

    async def send_input(
        self, thread_id: str, message: JsonValue, *, kind: InputKind
    ) -> None:
        active = await self._active_run(thread_id)
        self.backend.inbox.send(thread_id, active, kind, message)

    async def cancel(self, thread_id: str) -> None:
        await self._stop_run(thread_id)

    async def _stop_run(
        self,
        thread_id: str,
        run_id: str | None = None,
        reason: StopReason = "cancelled",
    ) -> None:
        try:
            active = await self._active_run(thread_id)
        except NoActiveRun:
            return
        if run_id is not None and run_id != active:
            return
        state = self.backend.inbox.stop(thread_id, active, reason)
        if state is None:
            return
        if state[0] != "paused":
            # Recover the gap between a saved graph interrupt and publishing the
            # paused phase. A running tool may itself call cancel on this host.
            if thread_id in self.executions:
                return
            with _saver(self.database, self.backend.pool) as saver:
                snapshot = await self._graph(saver).aget_state(_config(thread_id))
            if not any(_request(i).scope.run_id == active for i in snapshot.interrupts):
                return
        # A sender may see the committed pause while the lock holder is
        # returning it. Only a persisted pause is eligible for this retry.
        while True:
            try:
                await _drained(self._resume(thread_id, {}, False, stopping=active))
                return
            except ThreadBusy:
                current = self.backend.inbox.state(thread_id, active)
                if current is None or current[0] != "paused":
                    return
                await asyncio.sleep(0.025)

    def _boundary(
        self, scope: RunScope, kinds: frozenset[str], finish: bool
    ) -> Boundary:
        return self.backend.inbox.boundary(scope, kinds, finish=finish, now=time.time())

    def _stop_reason(self, scope: RunScope) -> StopReason | None:
        state = self.backend.inbox.state(scope.thread_id, scope.run_id)
        if state is None:
            return None
        _, reason, deadline = state
        if reason is None and deadline is not None and time.time() >= deadline:
            return self._save_stop(scope, "timeout")
        return reason

    def _save_stop(self, scope: RunScope, reason: StopReason) -> StopReason:
        saved = self.backend.inbox.stop(scope.thread_id, scope.run_id, reason)
        return reason if saved is None else saved[1]

    async def fork(
        self, thread_id: str, *, from_step: int, into: str | None = None
    ) -> RunStatus:
        """A new run on a new thread (`into`, or a new id) from the first
        `from_step` turns of the thread's latest run: its saved steps copied
        into the new thread by LangGraph time travel, the rest live (S8, ADR
        0122). The source thread is only read.

        Raises ValueError, before anything is written, for a thread with no
        run, a step its recording never reached, or a thread that already has
        runs; KeyError for an agent the current code doesn't have.
        """
        return await self.fork_for(thread_id, from_step=from_step, into=into)

    async def fork_for(
        self,
        thread_id: str,
        *,
        from_step: int,
        into: str | None,
        principal: ForkPrincipal | None = None,
    ) -> RunStatus:
        k = check_step(from_step)
        return await _drained(self._fork(thread_id, k, into or str(uuid4()), principal))

    async def resume(
        self,
        thread_id: str,
        answers: Mapping[str, Decision | Choice],
        *,
        accept_new_version: bool = False,
    ) -> RunStatus:
        """Continue a paused or killed run; answers apply by approval id or
        question id (a question's answer is a `Choice`, F9).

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
        status = await _drained(self._resume(thread_id, answers, accept_new_version))
        assert status is not None
        return status

    def trace_id(self, thread_id: str, run_id: str) -> str | None:
        """The trace id saved in the run's input (ADR 0061); None when the
        thread has no such run. A run saved before #101 has its derived one.

        Each run's input is its thread's checkpoint with source "input", whose
        `__start__` channel holds what `_start` saved; a resume's input holds
        the resume, not a run. Only reads: nothing about the run changes."""
        return _run_trace_ids(
            self.database, self.backend.pool, thread_id, only=run_id
        ).get(run_id)

    async def _start(
        self,
        thread_id: str,
        agent: str,
        task: RunTask,
        max_cost_usd: float | None,
        context: RunContext,
        timeout_s: float | None,
        *,
        fresh: bool,
    ) -> RunStatus:
        self.registry.agents[agent]  # an unknown agent fails before anything is saved
        with self._execution(thread_id) as graph:
            return await self._begin(
                graph,
                thread_id,
                str(uuid4()),
                agent,
                task,
                max_cost_usd,
                context,
                timeout_s,
                fresh=fresh,
            )

    async def _begin(
        self,
        graph: Pregel,
        thread_id: str,
        run_id: str,
        agent: str,
        task: RunTask,
        max_cost_usd: float | None,
        context: RunContext,
        timeout_s: float | None,
        *,
        fresh: bool = False,
    ) -> RunStatus:
        self.backend.require_start_tenant(thread_id, context)
        state = await graph.aget_state(_config(thread_id))
        raised = _raised(state) or (
            bool(state.next) and bool(await self._worker_error(graph, state, thread_id))
        )
        if state.next and not raised:
            if state.interrupts:
                raise RuntimeError(f"Thread {thread_id!r} has a paused run: resume it")
            raise RuntimeError(f"Thread {thread_id!r} has an unfinished run: resume it")
        if held() is None:
            self.backend.tag(
                thread_id, run_id, agent, task, max_cost_usd, context, self.code_version
            )
        run = {
            "thread_id": thread_id,
            "run_id": run_id,  # saved with the first checkpoint
            "agent": agent,
            "task": task,
            "deadline": None if timeout_s is None else time.time() + timeout_s,
            "max_cost_usd": max_cost_usd,  # read back on every resume (K11)
            "spend_enabled": self.spend is not None,
            "model_outcome_layout": _MODEL_OUTCOME_LAYOUT,
            # Read back on every resume, never re-supplied; only the
            # credentials handle, never a secret (K6).
            "context": context.model_dump(mode="json"),
            # The run's trace, read back on every resume, in any process (P4).
            "trace_id": new_trace_id(),
            # The state this run continues (ADR 0095): the thread's last
            # output, read under the fence, with any final writes a kill left
            # before its checkpoint applied; saved here, so every resume
            # continues the same state. A run that raised wrote no output,
            # and the earlier one it leaves isn't the last run's: none.
            "previous": None
            if fresh or raised
            else previous_state(carried(state.values.get("carried")), agent, context),
        }
        self.versions.begin(thread_id, run_id)
        return await self._invoke(
            graph,
            thread_id,
            run,
            _Execution(segment=self.backend.segments.first(thread_id)),
        )

    client_tool_clock: Callable[[], float] = staticmethod(time.time)

    async def client_pause(
        self, thread_id: str, run_id: str
    ) -> tuple[RunContext, list[ClientTool], list[ClientCall], str | None]:
        with _saver(self.backend.database, self.backend.pool) as saver:
            return await self._client_pause(self._graph(saver), thread_id, run_id)

    async def _client_pause(
        self, graph: Pregel, thread_id: str, run_id: str
    ) -> tuple[RunContext, list[ClientTool], list[ClientCall], str | None]:
        config = _config(thread_id)
        state = await graph.aget_state(config)
        calls = [
            request
            for pause in state.interrupts
            if isinstance(request := _request(pause), ClientCall)
            and request.scope.run_id == run_id
        ]
        if not calls:
            return RunContext(), [], [], None
        saved = await cast(BaseCheckpointSaver, graph.checkpointer).aget_tuple(config)
        assert saved is not None
        start = saved.checkpoint["channel_values"][START]
        return (
            RunContext.model_validate(start["context"]),
            client_tools(start["task"]),
            calls,
            start["task"].get("client_starter"),
        )

    def client_holder(self, call: ClientCall) -> str | None:
        entry = self.backend.ledger.client_execution(idempotency_key(call.scope))
        return None if entry is None else entry[0]

    def client_unavailable(self, call: ClientCall, reason: str) -> ToolFailure:
        if call.mutating and self.client_holder(call) is not None:
            return ToolFailure(
                "unknown_outcome",
                f"{reason}: {call.client_call.name} may have executed",
            )
        # A write that was never dispatched can be omitted from side effects.
        kind = "invalid_args" if call.mutating else "permanent"
        return ToolFailure(kind, reason, nothing_sent=True)

    async def reserve_client_calls(
        self,
        thread_id: str,
        run_id: str,
        *,
        principal: tuple[str, str],
        session: str,
        public_session: str,
        compatible: Callable[[ClientTool], bool],
    ) -> None:
        # Serialize reservation against inline resume/cancel. The ledger key also
        # prevents two HTTP replicas from granting the same effect.
        # A reservation must not bump an active or queued worker's token.
        threads = self.backend.retention_threads
        fence = threads.acquire(thread_id)
        try:
            with self._fenced(fence) as graph:
                context, specs, calls, _ = await self._client_pause(
                    graph, thread_id, run_id
                )
                if (context.tenant_id, context.user_id) != principal:
                    return
                names = {tool.name for tool in specs if compatible(tool)}
                for call in calls:
                    if (
                        call.mutating
                        and call.client_call.name in names
                        and call.deadline > self.client_tool_clock()
                    ):
                        self._reserve_client_call(call, session, public_session)
        finally:
            threads.release(fence)

    def _reserve_client_call(self, call: ClientCall, session: str, public: str) -> None:
        key = idempotency_key(call.scope)
        self.backend.ledger.reserve_client(key, session, public)
        reservation = self.backend.ledger.client_execution(key)
        if reservation is None:
            return
        # If a crash separated the ledger write and outbox append, regenerate
        # the grant for its original holder under the same outbox key.
        _, holder = reservation
        sink = self.events.sink
        assert sink is not None
        sink.emit(
            call.scope,
            event_key(call.scope.path, "CUSTOM", "client_tool_execution"),
            {
                "type": "CUSTOM",
                "path": list(call.scope.path),
                "name": "client_tool_execution",
                "value": {
                    "toolCallId": tool_call_id(
                        call.scope.run_id, call.scope.path, call.client_call.id
                    ),
                    "sessionId": holder,
                },
            },
        )

    async def _fork(
        self, thread_id: str, k: int, target: str, principal: ForkPrincipal | None
    ) -> RunStatus:
        with _saver(self.backend.database, self.backend.pool) as saver:
            source = _run_checkpoint(saver, thread_id)
        if source is None:
            raise ValueError(f"Thread {thread_id!r} has no run to fork")
        start = source.checkpoint["channel_values"][_START]
        context = RunContext.model_validate(start.get("context", {}))
        check_fork_access(context, principal)
        configured = self.registry.agents[start["agent"]]  # fail before writing
        limit = configured.timeout_s
        recorded = [r.path for r in self.backend.recordings.run(start["run_id"])]
        if recorded and k > (made := turns(recorded)):
            raise ValueError(f"Run {start['run_id']!r} made {made} turn(s), not {k}")
        self._validate_spend(context)  # the fork spends under this host's limits
        origin = ForkSource(thread_id=thread_id, run_id=start["run_id"], from_step=k)
        run = {
            **start,
            "thread_id": target,
            "run_id": str(uuid4()),
            "trace_id": new_trace_id(),
            "deadline": None if limit is None else time.time() + limit,
            "spend_enabled": self.spend is not None,
            "model_outcome_layout": _MODEL_OUTCOME_LAYOUT,
            # Read back by the entrypoint on every execution (`_Reuse`).
            "fork": {
                **origin.model_dump(mode="json"),
                "checkpoint_id": source.checkpoint["id"],
                "reuse": sorted(
                    {
                        task
                        for task, channel, _ in source.pending_writes or ()
                        if channel == _RETURN
                    }
                ),
            },
        }
        with self._execution(target) as graph:
            saver = cast(BaseCheckpointSaver, graph.checkpointer)
            if saver.get_tuple(_config(target)) is not None:
                raise ValueError(
                    f"Thread {target!r} already has runs: fork into a new one"
                )
            forked(self.backend, origin, target, run["run_id"], context)
            self.backend.tag(
                target,
                run["run_id"],
                start["agent"],
                start["task"],
                start.get("max_cost_usd"),
                context,
                self.code_version,
            )
            version = source.checkpoint["channel_versions"][_START]
            first = Checkpoint(
                **{
                    **source.checkpoint,
                    "channel_values": {_START: run},
                    "channel_versions": {_START: version},
                    "versions_seen": {"__input__": {}},
                    "updated_channels": [_START],
                }
            )
            metadata = CheckpointMetadata(source="input", step=-1, parents={})
            root = {"configurable": {"thread_id": target, "checkpoint_ns": ""}}
            saver.put(cast(Any, root), first, metadata, {_START: version})
            self.versions.begin(target, run["run_id"])
            return await self._invoke(
                graph,
                target,
                None,  # the saved input: the entrypoint runs from it, as on a resume
                _Execution(segment=self.backend.segments.first(target)),
            )

    async def _resume(
        self,
        thread_id: str,
        answers: Mapping[str, Decision | Choice],
        accept: bool,
        *,
        stopping: str | None = None,
    ) -> RunStatus | None:
        checked = None
        if held() is None:
            # A refusal should not acquire a fence or interrupt a current worker.
            with _saver(self.backend.database, self.backend.pool) as saver:
                graph = self._graph(saver)
                state = await graph.aget_state(_config(thread_id))
                if state.next and not _raised(state):
                    checked = await _saved_run(graph, state)
                    self._check_resume_code(thread_id, checked, state)
        with self._execution(thread_id) as graph:
            return await self._resume_locked(
                graph, thread_id, answers, accept, stopping, checked=checked
            )

    async def _resume_locked(
        self,
        graph: Pregel,
        thread_id: str,
        answers: Mapping[str, Decision | Choice],
        accept: bool,
        stopping: str | None = None,
        *,
        checked: str | None = None,
    ) -> RunStatus | None:
        state = await graph.aget_state(_config(thread_id))
        latest = self.backend.stamps.latest(thread_id)
        if stopping is not None and (
            not state.interrupts or latest is None or latest[0] != stopping
        ):
            return None
        lease = held()
        if (
            stopping is None
            and lease is not None
            and await _saved_run(graph, state) != lease.run_id
        ):
            # A queued run nobody started yet, or whose first holder died
            # before its input was saved: start it under its queued run id.
            request = self.backend.requests.get(thread_id, lease.run_id)
            if request is None:
                raise RuntimeError(f"Run {lease.run_id!r} has no queued request")
            return await self._begin(
                graph,
                thread_id,
                request.run_id,
                request.agent,
                request.task,
                request.max_cost_usd,
                request.context,
                request.timeout_s,
                fresh=request.fresh,
            )
        if state.next and (error := await self._worker_error(graph, state, thread_id)):
            raise RuntimeError(error)
        pending = [(_request(i), i.id) for i in state.interrupts]
        if isinstance(answers, PauseAnswers):
            # A CLI can read the pause before a different process resumes
            # it. Check under the execution lock before delivering anything.
            open_ids = {
                request_id(request)
                for request, _ in pending
                if request.scope.run_id == answers.run_id
            }
            if (
                not open_ids
                or not open_ids.issuperset(answers)
                or self.backend.outbox.thread(thread_id, answers.seq)
            ):
                raise PauseChanged(f"the pause on thread {thread_id!r} has changed")
        if not state.next or _raised(state):
            # Nothing left, or a run that raised: replaying won't fix it (K2).
            raise RuntimeError(f"Thread {thread_id!r} has no run to resume")
        if lease is None and (run_id := await _saved_run(graph, state)) != checked:
            self._check_resume_code(thread_id, run_id, state)
        saved_input = await cast(BaseCheckpointSaver, graph.checkpointer).aget_tuple(
            _config(thread_id)
        )
        start = (
            {}
            if saved_input is None
            else saved_input.checkpoint["channel_values"].get(START, {})
        )
        if self.spend is None and start.get("spend_enabled"):
            raise RuntimeError("This run requires its spend limits to resume")
        # A killed segment leaves its answered questions in the saved state,
        # so only a pause this host saw end its segment names who waits.
        self._resumed(
            thread_id,
            self.backend.stamps.waiting(thread_id),
            accept,
            task=start.get("task", ""),
        )
        if latest is not None:
            self.backend.inbox.phase(thread_id, latest[0], "running")
        if timer := self.pause_timers.pop(thread_id, None):
            timer.cancel()
        ids = {_delivery(request): pause for request, pause in pending}
        given = {
            _delivery(request): answers[request_id(request)]
            for request, _ in pending
            if request_id(request) in answers
        }
        saved = self.backend.answers.deliver(thread_id, ids, given, time.time())
        resume = {ids[key]: _wire(value) for key, value in given.items()}
        resume |= {ids[key]: answer for key, (answer, _) in saved.items()}
        return await self._invoke(
            graph,
            thread_id,
            Command(resume=resume),
            _Execution(
                segment=self.backend.segments.next(thread_id),
                received={key: at for key, (_, at) in saved.items()},
                asked_before=frozenset(request_id(r) for r, _ in pending),
            ),
        )

    def _check_resume_code(
        self, thread_id: str, run_id: str | None, state: StateSnapshot
    ) -> None:
        if run_id is None:
            return
        request = self.backend.requests.get(thread_id, run_id)
        version = None if request is None else request.code_version
        if version != self.code_version:
            recorded = turns([r.path for r in self.backend.recordings.run(run_id)])
            pending = [turn(_request(i).scope.path) or 1 for i in state.interrupts]
            raise NoWorker(thread_id, version, max(1, recorded, *pending))

    async def _invoke(
        self, graph: Pregel, thread_id: str, input: object, execution: _Execution
    ) -> RunStatus:
        """One segment: observers see it start and end with its status."""
        config = _config(thread_id)
        segment = execution.segment
        self.executions[thread_id] = execution
        self.backend.stamps.paused(thread_id, [])  # until this segment ends in a pause
        stop = None
        try:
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
                client_deadline = min(
                    (r.deadline for r in requests if isinstance(r, ClientCall)),
                    default=None,
                )
                stop = self.backend.inbox.pause(
                    thread_id, status.run_id, client_deadline=client_deadline
                )
                if stop is None:
                    self._schedule_deadline(thread_id, status.run_id)
            else:
                status = Finished(
                    run_id=output["run_id"],
                    result=AgentResult.model_validate(output["result"]),
                )
            assert execution.run is not None  # set by the entrypoint, which ran
            self.observers.run_finished(execution.run, status)
        finally:
            del self.executions[thread_id]
            self.traces.pop(thread_id, None)
        if stop is not None:
            finished = await self._resume_locked(
                graph, thread_id, {}, False, status.run_id
            )
            assert finished is not None
            return finished
        if isinstance(status, Paused):
            settle_pause(thread_id, status.run_id)
        return status

    def close(self) -> None:
        for timer in self.pause_timers.values():
            timer.cancel()
        self.pause_timers.clear()

    def _schedule_deadline(self, thread_id: str, run_id: str) -> None:
        state = self.backend.inbox.state(thread_id, run_id)
        assert state is not None
        deadline = state[2]
        if deadline is None:
            return

        def expire() -> None:
            self.pause_timers.pop(thread_id, None)
            task = asyncio.create_task(self._stop_run(thread_id, run_id, "timeout"))
            task.add_done_callback(_report_timer_failure)

        self.pause_timers[thread_id] = asyncio.get_running_loop().call_later(
            max(0, deadline - time.time()), expire, context=Context()
        )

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
            self.backend.inbox.phase(
                execution.run.thread_id, execution.run.run_id, "closed"
            )
            if isinstance(error, SandboxUnavailable):
                scope = RunScope(
                    thread_id=execution.run.thread_id,
                    run_id=execution.run.run_id,
                    path=(),
                )
                self.events.run_failed(scope, execution.segment, str(error))
            self.observers.run_raised(execution.run, type(error).__name__, str(error))

    @contextmanager
    def _execution(self, thread_id: str) -> Generator[Pregel]:
        """One execution of the thread: the one place it takes the thread's
        fence and opens its saver, both held until `start` or `resume` returns.

        The execution runs inside the fence (`fenced`), so every write it and
        the tasks LangGraph starts for it make, to the host's stores, the
        kernel's and the saver, checks the fence's token (C6). A worker's lease
        on the thread is its hold: its token is the fence, and no lock is taken
        (S7, ADR 0106).
        """
        lease = held()
        if lease is not None and lease.thread_id == thread_id:
            with self._fenced(Fence(thread_id=thread_id, token=lease.token)) as graph:
                yield graph
            return
        threads = self.backend.threads
        fence = threads.acquire(thread_id)
        try:
            with self._fenced(fence) as graph:
                yield graph
        finally:
            threads.release(fence)

    @contextmanager
    def _fenced(self, fence: Fence) -> Generator[Pregel]:
        with fenced(fence), _saver(self.backend.database, self.backend.pool) as saver:
            yield self._graph(saver)

    def _graph(self, saver: BaseCheckpointSaver) -> Pregel:
        @entrypoint(checkpointer=saver)
        async def run(start: dict[str, Any]) -> dict[str, JsonValue]:
            # Replayed from the saved input on every resume: the run id is read
            # back, never regenerated.
            scope = RunScope(
                thread_id=start["thread_id"], run_id=start["run_id"], path=()
            )
            agent = bind_client_tools(
                self.registry.agents[start["agent"]], start["task"]
            )
            execution = self.executions[scope.thread_id]
            layout = start.get("model_outcome_layout")
            if layout not in (None, _MODEL_OUTCOME_LAYOUT):
                raise RuntimeError(f"Unsupported model outcome layout: {layout!r}")
            if layout == _MODEL_OUTCOME_LAYOUT:
                execution.save_model_outcome = partial(_kept, save_failures=True)
            elif self.events.sink is not None:
                # Unmarked inputs used this host configuration to choose the layout.
                execution.save_model_outcome = _kept
            self.backend.inbox.begin(
                scope.thread_id,
                scope.run_id,
                start.get("deadline"),
                accepts_input=callable(getattr(agent.brain, "fold_input", None)),
            )
            # A run saved before K6 has no context: it acts for nobody.
            context = RunContext.model_validate(start.get("context", {}))
            run = RunInfo(
                thread_id=scope.thread_id,
                run_id=scope.run_id,
                agent=start["agent"],
                context=context,
            )
            if start.get("spend_enabled", False):
                if self.spend is None:
                    raise RuntimeError("This run requires its spend limits to resume")
                self._validate_spend(context)
                execution.spend = self.spend
            execution.legacy = "deadline" not in start
            execution.run = run
            # A run saved before #101 has no trace id: one from its run id.
            self.traces[scope.thread_id] = start.get("trace_id") or derived_trace_id(
                scope.run_id
            )
            continued = start.get("previous")  # None before #184 (ADR 0095)
            if start.get("fork") is not None:  # what this fork reuses (S8)
                execution.reuse = _Reuse.read(start["fork"], saver, self.backend)
            self.observers.run_started(run)  # once per segment, as RUN_STARTED
            if continued is not None:
                self.observers.run_continues(run, continued)
            self.observers.run_input(run, start["task"], start.get("max_cost_usd"))
            segment = execution.segment
            # The run id is saved by now (it is the saved input), so a kill from
            # here on is resumed under the run id this event names (X9).
            self.events.run_started(scope, segment)
            kept: list[dict[str, JsonValue]] = []
            try:
                result = await self.agents.start(
                    agent,
                    start["task"],
                    scope,
                    self.registry.run_step_budget,
                    run_cap(start.get("max_cost_usd"), context),
                    context,
                    tally=execution.tally.add,
                    previous=continued,
                    keep=kept.append,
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
            self.backend.inbox.phase(scope.thread_id, scope.run_id, "closed")
            self.events.run_finished(scope, segment, result)
            # Saved with the run's last checkpoint: the thread's next run goes
            # on from the root's final state if this run is done, else afresh.
            last = Carried.of(start["agent"], context, kept[0]) if kept else None
            return {
                "run_id": scope.run_id,
                "result": result.model_dump(mode="json"),
                "carried": None if last is None else last.model_dump(mode="json"),
            }

        return run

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
            reuse = self.executions[scope.thread_id].reuse
            if reuse is not None:  # a fork: a reused step returns the source's
                saved = reuse.served(scope.path)
                if saved is not _LIVE:
                    return cast(JsonValue, saved)
            attempt = 1 if self.attempts is None else self.attempts.increment(scope)
            return await body(attempt)

        return _task(scope.path, counted)


class _Runtime(AgentRuntime):
    """One agent's steps under `scope.path`, each its own task, registered in call order."""

    def __init__(
        self, host: LangGraphHost, agent: Agent, scope: RunScope, context: RunContext
    ):
        execution = host.executions[scope.thread_id]
        if any(isinstance(tool, ClientTool) for tool in agent.tools):
            agent = replace(
                agent, extensions=(*agent.extensions, ClientTools(self._wait_client))
            )
        super().__init__(
            host, agent, scope, context, save_outcome=execution.save_model_outcome
        )
        self.host = host
        if execution.reuse is not None:
            self.fork_boundaries = execution.reuse.boundaries
        self.spend_step = (
            None
            if execution.spend is None
            else SpendStep(
                execution.spend,
                context,
                settlement=self.model_accounting,
                save=host._saved,
                ask=self._ask,
                journal=host.backend.marks.spend_calls,
                tally=execution.tally.add,
            )
        )
        self.window_metered = self.spend_step is not None
        if self.spend_step is not None:
            self.model.accounting = self.spend_step
        if self.window_metered and self.desk.store is None:
            self.desk.store = host.backend.approvals
        self.activated = not host.executions[
            scope.thread_id
        ].legacy or host.backend.inbox.activated(scope)

    def boundary(
        self,
        path: tuple[str, ...],
        kinds: frozenset[str] = frozenset(),
        *,
        finish: bool = False,
    ) -> Boundary:
        if self.activated or finish:
            return super().boundary(path, kinds, finish=finish)
        scope = self.scope.model_copy(update={"path": (*self.scope.path, *path)})
        return self.host.backend.inbox.boundary(
            scope, kinds, finish=False, now=time.time(), freeze_empty=True
        )

    def _step(
        self, scope: RunScope, body: Callable[[int], Awaitable[JsonValue]]
    ) -> Awaitable[JsonValue]:
        async def live(attempt: int) -> JsonValue:
            if not self.activated:
                self.host.backend.inbox.activate(self.scope)
                self.activated = True
            return await body(attempt)

        return self.host.step(scope, live)

    def llm(self, effect: CallLLM) -> Awaitable[ModelResult]:
        self.model_turns += 1
        scope = child_scope(self.scope, effect.effect_id)

        async def body(attempt: int) -> JsonValue:
            try:
                result = await self.model.run(effect, scope, attempt)
            except ModelFailure as failure:
                # Saved like any result, so a replay hands the kernel the same
                # failure without calling the model again (K5), with the charge
                # for the calls it lost to kills, if any (ADR 0062).
                return saved_model_failure(failure)
            saved = result.model_dump(mode="json")
            if self.spend_step is not None:
                saved["spend_questions"] = self.spend_step.questions
            return saved

        pending = self._step(scope, body)
        return self._model_result(pending)

    async def _model_result(self, pending: Awaitable[JsonValue]) -> ModelResult:
        value = await pending
        assert isinstance(value, dict)
        if self.spend_step is not None:
            questions = value.get("spend_questions", 0)
            assert isinstance(questions, int)
            self.spend_step.questions = questions
        return saved_model_result(value)

    def tool(self, effect: CallTool) -> Awaitable[EffectResult]:
        scope = child_scope(self.scope, effect.effect_id)
        spec = self.specs[effect.call.name]

        async def body(attempt: int) -> JsonValue:
            tools = self.tools
            if isinstance(spec, ClientTool):
                tools = copy(tools)
                tools.events = None  # the app supplies the AG-UI result
            result = await tools.run(effect, scope, spec, attempt)
            return result.model_dump(mode="json")

        return _parsed(EffectResult, self._step(scope, body))

    async def _wait_client(
        self, call: ToolCall, ctx: ToolContext, spec: ClientTool
    ) -> JsonValue:
        scope = ctx.scope
        execution = self.host.executions[scope.thread_id]

        async def stamp() -> JsonValue:
            return self.host.client_tool_clock() + spec.wait_s

        deadline = await _task((*scope.path, "client_deadline"), stamp)
        request = ClientCall(
            scope=scope,
            question_id="/".join((*scope.path, "client")),
            text=f"Waiting for {call.name}",
            client_call=call,
            deadline=deadline,
            mutating=spec.risk != "read",
        )
        if reason := self.host._stop_reason(scope):
            raise self.host.client_unavailable(request, reason)
        try:
            answer = interrupt(
                request.model_dump(mode="json"), response_schema=ChoiceAnswer
            )
        except GraphInterrupt as pause:
            execution.asked.update((i.id, i) for i in pause.args[0])
            raise
        if answer.option_id == "expired":
            raise self.host.client_unavailable(request, "app unavailable")
        if answer.note is not None:
            raise ToolFailure("permanent", answer.note)
        return answer.text

    def agent(self, effect: RunAgent) -> Awaitable[EffectResult]:
        """The sub-agent's own task: its steps are nested tasks under its path."""
        scope = child_scope(self.scope, effect.effect_id)

        async def body(attempt: int) -> JsonValue:
            execution = self.host.executions[scope.thread_id]
            segment = execution.segment
            try:
                result = await self.host.agents.run(
                    effect,
                    scope,
                    attempt,
                    segment=segment,
                    context=self.context,
                    tally=execution.tally.add,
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
                ids = [request_id(r) for r in sorted(own, key=_order)]
                self.host.events.subagent_suspended(scope, segment, ids)
                raise
            return result.model_dump(mode="json")

        return _parsed(EffectResult, self._step(scope, body))

    def ask(self, effects: list[AskHuman]) -> Awaitable[list[EffectResult]]:
        """One task per question, so each is its own interrupt with its own id."""
        return _joined([self._ask(effect) for effect in effects])

    def _ask(self, effect: AskHuman) -> Awaitable[EffectResult]:
        scope = child_scope(self.scope, effect.effect_id)
        execution = self.host.executions[scope.thread_id]
        asked, received = execution.asked, execution.received
        observers = self.host.observers

        async def stamp() -> JsonValue:
            stamped = self.desk.stamp(effect, time.time())
            shown = await self.desk.show(stamped)
            self.host.events.asked(scope, shown.request)  # its card (F9)
            return shown.model_dump(mode="json")

        async def body(attempt: int) -> JsonValue:
            watch = EffectContext.at(scope, attempt)
            observers.effect_started(watch, effect)
            # A saved nested task, so `expires_at` is stamped once, at first emission.
            emitted = AskHuman.model_validate(
                await _task((*scope.path, "stamp"), stamp)
            )
            asking = emitted.request
            request = asking.model_dump(mode="json")
            # A question's answer is a Choice (F9), an approval's a Decision.
            schema = ChoiceAnswer if isinstance(asking, Question) else Answer
            answer: Decision | Choice | None = None
            # The store answers first; an untyped answer leaves the question open.
            arrived = received.get(_delivery(asking))
            while True:
                reason = self.host._stop_reason(scope)
                result = (
                    await self.desk.cancel(emitted, reason)
                    if reason is not None
                    else await self.desk.decide(emitted, answer, arrived or time.time())
                )
                if result is not None:
                    break
                try:
                    answer = interrupt(request, response_schema=schema)
                except GraphInterrupt as pause:
                    asked.update((i.id, i) for i in pause.args[0])
                    observers.human_requested(watch, asking)
                    if request_id(asking) not in execution.asked_before:
                        at = self.desk.asked_at(asking)
                        observers.human_asked(watch, asking, at)
                    raise
                except ValidationError as error:
                    if not is_invalid_resume(error):
                        raise
                    answer = None  # rejected; asked again under the same id
            report_settled(observers, watch, emitted, result, arrived, original=effect)
            return result.model_dump(mode="json")

        return _parsed(EffectResult, self._step(scope, body))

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
    legacy: bool = False
    # When each answer delivered to this invocation arrived, by approval id.
    received: dict[str, float] = field(default_factory=dict)
    # The questions asked in this invocation, by interrupt id.
    asked: dict[str, Interrupt] = field(default_factory=dict)
    # The approval ids the last pause asked, as the saved state names them:
    # asking one again isn't a new question (P4).
    asked_before: frozenset[str] = frozenset()
    # The run this invocation replays, as its entrypoint read it.
    run: RunInfo | None = None
    spend: SpendGuard | None = None
    save_model_outcome: SaveOutcome | None = None
    # What the run has spent, counted from zero as this invocation replays it:
    # a pause reports it (ADR 0065).
    tally: Tally = field(default_factory=Tally)
    # A fork's source steps, as its entrypoint read them (S8).
    reuse: _Reuse | None = None


@dataclass
class _Reuse:
    """The saved steps a fork takes from its source (ADR 0122): each task id
    saved when the fork began, with its result as the source saved it."""

    from_step: int
    saved: dict[str, Any]
    ids: frozenset[str]
    boundaries: ForkBoundaries

    @classmethod
    def read(
        cls, fork: Mapping[str, Any], saver: BaseCheckpointSaver, backend: Backend
    ) -> _Reuse:
        """The fork's source steps, read from the source thread's checkpoint."""
        config: Any = {
            "configurable": {
                "thread_id": fork["thread_id"],
                "checkpoint_ns": "",
                "checkpoint_id": fork["checkpoint_id"],
            }
        }
        ids = frozenset(fork["reuse"])
        found = saver.get_tuple(config)
        saved = (
            {}
            if found is None
            else {
                task: value
                for task, channel, value in found.pending_writes or ()
                if channel == _RETURN and task in ids
            }
        )
        source = ForkSource.model_validate(fork)
        return cls(source.from_step, saved, ids, ForkBoundaries(backend, source))

    def served(self, path: tuple[str, ...]) -> object:
        """The source's result for the task running now at `path`, or `_LIVE`.

        Called first thing in a task, where LangGraph's config names the task:
        its checkpoint namespace ends in `:<task id>`.
        """
        if not reusable(path, self.from_step):
            return _LIVE
        task = str(get_config()["configurable"]["checkpoint_ns"]).rsplit(":", 1)[-1]
        if task in self.ids:
            if task not in self.saved:
                raise ForkDiverged(f"/{'/'.join(path)}: the source's step is gone")
            return self.saved[task]
        if root_model_call(path):
            raise ForkDiverged(f"/{'/'.join(path)}: the source run has no such turn")
        return _LIVE


class LangGraphStores(Backend):
    """Every store of a LangGraph host's database, and its checkpointer: what the
    retention job deletes from (S9, `contract.retention.retain`)."""

    @cached_property
    def checkpoints(self) -> _Checkpoints:
        return _Checkpoints(self.database, self.pool)

    def erase_stores(self) -> dict[str, EraseStore]:
        """Bind the receipt to the actual stores used by this host.

        Run records, recordings and sessions share a transaction. Checkpoints
        can contain earlier turns of the same thread, so the whole matching
        thread is the deletion unit.
        """
        rows = self.erasure
        erased: set[tuple[str, str]] = set()

        def against_run_data(tenant: str, code: str, *, store: str) -> int:
            key = erasure_key(tenant, code)
            if (tenant, code) not in erased:
                self.erase_run_data(tenant, code, key)
                erased.add((tenant, code))
            return rows.count(tenant, key, store)

        return {
            "memory": Eraser(rows.erase_memory),
            **{
                name: Eraser(partial(against_run_data, store=name))
                for name in ("run_records", "recordings", "sessions")
            },
            "eval_cases": Eraser(rows.erase_evals),
        }

    def erase_run_data(self, tenant: str, code: str, operation: str) -> None:
        rows = self.erasure
        threads = self.retention_threads
        pending = rows.pending(tenant, operation)
        for thread in rows.threads(tenant):
            if thread not in pending and not (
                rows.matches_thread(thread, code)
                or self.checkpoints.contains(thread, code)
            ):
                continue
            fence = threads.acquire(thread)
            try:
                with fenced(fence):
                    # Another erasure or retention job may have run after discovery.
                    if thread not in rows.pending(tenant, operation) and not (
                        rows.matches_thread(thread, code)
                        or self.checkpoints.contains(thread, code)
                    ):
                        continue
                    rows.plan_thread(tenant, operation, thread)
                    for trace_id in _run_trace_ids(
                        self.database, self.pool, thread
                    ).values():
                        rows.remember_trace(tenant, operation, trace_id)
                    self.checkpoints.forget(thread)
                    rows.erase_thread(operation, tenant, thread)
            finally:
                threads.release(fence)


def _run_trace_ids(
    database: Path | str, pool: Pool | None, thread: str, *, only: str | None = None
) -> dict[str, str]:
    with _saver(database, pool) as saver:
        traces = {}
        for saved in saver.list(_config(thread), filter={"source": "input"}):
            start = saved.checkpoint["channel_values"].get(_START)
            if not isinstance(start, dict) or not (run_id := start.get("run_id")):
                continue
            if only is None or only == run_id:
                traces.setdefault(
                    run_id, start.get("trace_id") or derived_trace_id(run_id)
                )
                if only is not None:
                    break
        return traces


class _Checkpoints:
    """A thread's checkpoints and writes, deleted through LangGraph's own
    `delete_thread`, which runs as a fenced save (C6): the retention job holds the
    thread's fence while it deletes."""

    def __init__(self, database: Path | str, pool: Pool | None = None):
        self.database, self.pool = database, pool
        _checkpoints(database, pool)

    def contains(self, thread_id: str, code: str) -> bool:
        with _saver(self.database, self.pool) as saver:
            return any(
                contains_code(
                    (item.checkpoint, item.metadata, item.pending_writes), code
                )
                for item in saver.list({"configurable": {"thread_id": thread_id}})
            )

    def forget(self, thread_id: str) -> None:
        with _saver(self.database, self.pool) as saver:
            saver.delete_thread(thread_id)


def _report_timer_failure(task: asyncio.Task[None]) -> None:
    if not task.cancelled() and (error := task.exception()) is not None:
        _log.error("Could not stop the timed-out paused run", exc_info=error)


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
    with extra_imports("postgres"):
        from langgraph.checkpoint.postgres import PostgresSaver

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
    lock stays held until every step has stopped. K10 requests cancellation
    through the inbox so that the kernel can finish work at its boundary.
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
    scope: RunScope,
    first: Callable[[], Awaitable[JsonValue]],
    *,
    save_failures: bool = False,
) -> JsonValue:
    """Save the model outcome, including charges, before emitting UI facts."""
    path = (*scope.path, "outcome")
    if not save_failures:
        return await _task(path, first)

    async def outcome() -> JsonValue:
        try:
            return await first()
        except ModelFailure as failure:
            return saved_model_failure(failure)

    saved = await _task(path, outcome)
    if isinstance(saved, dict) and "failure" in saved:
        saved_model_result(saved)  # Raise the same typed failure with its saved charge.
    return saved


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


def _run_checkpoint(
    saver: BaseCheckpointSaver, thread_id: str
) -> CheckpointTuple | None:
    """The checkpoint holding the thread's latest run: its input, the one every
    step of the run is saved against; None before any run."""
    for found in saver.list(_config(thread_id)):
        if found.metadata.get("source") == "input":
            return found
    return None


async def _saved_run(graph: Pregel, state: StateSnapshot) -> str | None:
    """The run id of the thread's last saved run: a finished run's output, or an
    unfinished one's saved input; None on a thread with no run saved."""
    if not state.next:
        return (state.values or {}).get("run_id")
    saver = cast(BaseCheckpointSaver, graph.checkpointer)
    saved = await saver.aget_tuple(state.config)
    assert saved is not None  # an unfinished run has its input checkpoint
    return saved.checkpoint["channel_values"][_START]["run_id"]


def _raised(state: StateSnapshot) -> bool:
    """The run raised and saved its error: replaying won't fix it (K2)."""
    return any(task.error for task in state.tasks)


def _request(pause: Interrupt) -> ApprovalRequest | Question:
    """An interrupt's request: an approval, or a question (F9)."""
    return _REQUEST.validate_python(pause.value)


_REQUEST: TypeAdapter[ApprovalRequest | Question] = TypeAdapter(
    ApprovalRequest | ClientCall | Question
)


def _delivery(request: ApprovalRequest | Question) -> str:
    """The key a delivered answer is kept under: the run's id and the request's.

    A thread's later run asks at the same ids, so an answer kept for one run
    must never settle another's (invariant 7: thread, run and effect path).
    """
    return f"{request.scope.run_id}/{request_id(request)}"


def _wire(answer: object) -> object:
    """A typed answer as JSON for the checkpoint; anything else as sent, to be rejected."""
    return answer.model_dump(mode="json") if isinstance(answer, BaseModel) else answer


def _order(request: ApprovalRequest | Question) -> list[str | int]:
    """Positional order of approval and question ids: `tool:0.2` before `tool:0.10`."""
    parts = re.split(r"(\d+)", request_id(request))
    return [int(part) if part.isdigit() else part for part in parts]
