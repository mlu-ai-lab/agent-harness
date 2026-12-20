"""In-process execution with no checkpoints and inline human answers.

The whole run is one segment (R2 never pauses), so its AG-UI run is `<run_id>.0`:
RUN_STARTED when it starts, RUN_FINISHED when it ends (C5).

A thread's runs continue one transcript (ADR 0095), in this host's memory: a
run that ends done leaves its root's final state for the thread, and the next
run of the same agent for the same actor starts from it. Any other end, a raise
included, leaves nothing to go on from.

A fork (S8, E2's replay from step k, ADR 0122) needs the host's `database`,
which holds the thread's runs (the outbox) and their recordings. The thread's
latest run is the source; the fork runs on the current agents, and every model
call, tool call and question of the source's first k turns is served from its
recording at its effect path, without its pipeline, observers or events, as a
durable host hands back a saved step. The request may differ (a changed prompt):
the path is what matches. A sub-agent of those turns runs again, its own steps
served the same way. Everything after turn k runs live in the fork's run scope.
"""

import asyncio
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from uuid import uuid4

from pydantic import JsonValue

from contract.agent import run_cap
from contract.attempts import AttemptStore
from contract.charges import model_failure, model_result
from contract.client_tools import bind_client_tools
from contract.fence import ThreadBusy
from contract.forks import (
    ForkDiverged,
    ForkPrincipal,
    ForkSource,
    check_fork_access,
    check_step,
    reusable,
    root_model_call,
    turns,
)
from contract.leases import deployment_version
from contract.observer import Observer, RunInfo, report_settled
from contract.pinning import Pinner
from contract.recording import RecordedDecision, Recording, RunRecords
from contract.run_input import RunTask
from contract.runs import Carried, previous_state
from contract.spend import SpendGuard, SpendStep
from kernel.agent import Agent, FailClosed, Registry
from kernel.approval import request_hash, request_id
from kernel.context import CredentialResolver, RunContext
from kernel.control import Boundary, InputKind, StopReason, run_timeout
from kernel.effects import (
    AskHuman,
    CallLLM,
    CallTool,
    Choice,
    Decision,
    EffectResult,
    RunAgent,
)
from kernel.ids import RunScope, child_path, child_scope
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
    RunStatus,
    ToolPort,
)
from runtimes.wiring import (
    AgentRuntime,
    Backend,
    ForkBoundaries,
    HostBase,
    forked,
    new_trace_id,
)


@dataclass
class _Served:
    """What a fork serves from its source's recording (ADR 0122): the last
    attempt of each step it reuses, and how each reused question settled."""

    from_step: int
    steps: dict[tuple[str, ...], Recording]
    asks: dict[tuple[tuple[str, ...], str], RecordedDecision]
    boundaries: ForkBoundaries

    def step(self, path: tuple[str, ...], kind: str) -> Recording | None:
        """The recorded step at `path`, if the fork reuses it; a root model
        call of a reused turn must be recorded."""
        if not reusable(path, self.from_step):
            return None
        recorded = self.steps.get(path)
        if recorded is not None and recorded.kind == kind:
            return recorded
        if root_model_call(path):
            raise ForkDiverged(f"/{'/'.join(path)}: the source run has no such turn")
        return None

    def ask(self, path: tuple[str, ...], effect: AskHuman) -> EffectResult | None:
        """The recorded settlement of a reused question, as the source's ask
        step returned it; None to ask it live."""
        request = effect.request  # an approval, or a question (F9)
        if not reusable(path, self.from_step):
            return None
        asked = request_id(request)
        recorded = self.asks.get((request.scope.path, asked))
        if recorded is None:
            return None
        if recorded.args_hash != request_hash(request):
            raise ForkDiverged(f"{asked}: asked about other arguments")
        if recorded.decision is not None:
            value = recorded.decision.model_dump(mode="json")
            return EffectResult(effect_id=effect.effect_id, value=value)
        return EffectResult(
            effect_id=effect.effect_id,
            error_kind="retryable",
            error=recorded.stale or "Stale: the decision was for other arguments",
        )


@dataclass
class _LiveControl:
    deadline: float | None
    accepts_input: bool
    inputs: list[tuple[InputKind, JsonValue]] = field(default_factory=list)
    stop: StopReason | None = None
    closed: bool = False


class PlainHost(HostBase, Host):
    def __init__(
        self,
        registry: Registry,
        *,
        model: ModelPort,
        tools: ToolPort,
        human: HumanPort | None = None,
        sink: EventSink | None = None,
        validator: ArgsValidator | None = None,
        pinner: Pinner | None = None,
        attempts: AttemptStore | None = None,
        observers: Sequence[Observer] = (),
        database: Path | str | None = None,
        credentials: CredentialResolver | None = None,
        spend: SpendGuard | None = None,
    ):
        self.human = human
        self.running: dict[str, _LiveControl] = {}
        # Each thread's carried state, in this process only (ADR 0095).
        self.carried: dict[str, Carried] = {}
        # The stores for HTTP thread ownership and forks.
        self.backend = None if database is None else Backend(database)
        self.code_version = deployment_version()
        # What each running fork serves, by run id (S8).
        self.serving: dict[str, _Served] = {}
        super().__init__(
            registry,
            model=model,
            tools=tools,
            sink=sink,
            validator=validator,
            pinner=pinner,
            attempts=attempts,
            observers=observers,
            credentials=credentials,
            spend=spend,
        )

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
        if thread_id in self.running:
            raise ThreadBusy(f"Thread {thread_id!r} is already running")
        context = context or RunContext()
        if self.backend is not None:
            self.backend.require_start_tenant(thread_id, context)
        self._validate_spend(context)
        run_cap(max_cost_usd, context)
        self.registry.agents[agent]
        if fresh:
            # Consume the old state. Only this run's successful end can
            # leave state for the next run.
            self.carried.pop(thread_id, None)
            previous = None
        else:
            previous = self._previous(thread_id, agent, context)
        return await self._run(
            thread_id,
            str(uuid4()),
            agent,
            task,
            max_cost_usd,
            context,
            previous,
            timeout_s,
        )

    async def _run(
        self,
        thread_id: str,
        run_id: str,
        agent: str,
        task: RunTask,
        max_cost_usd: float | None,
        context: RunContext,
        previous: dict[str, JsonValue] | None,
        timeout_s: float | None = None,
    ) -> RunStatus:
        cost = run_cap(max_cost_usd, context)
        if self.backend is not None:
            self.backend.tag(
                thread_id, run_id, agent, task, max_cost_usd, context, self.code_version
            )
        configured = self.registry.agents[agent]
        scope = RunScope(thread_id=thread_id, run_id=run_id, path=())
        run = RunInfo(thread_id=thread_id, run_id=run_id, agent=agent, context=context)
        self.versions.begin(thread_id, run_id)
        self.traces[thread_id] = new_trace_id()  # nothing is saved (R2)
        self.observers.run_started(run)
        if previous is not None:
            self.observers.run_continues(run, previous)
        self.observers.run_input(run, task, max_cost_usd)
        kept: list[dict[str, JsonValue]] = []
        timeout = run_timeout(timeout_s, configured.timeout_s)
        live = _LiveControl(
            None if timeout is None else time.monotonic() + timeout,
            callable(getattr(configured.brain, "fold_input", None)),
        )
        self.running[thread_id] = live
        try:
            self.events.run_started(scope, 0)
            result = await self.agents.start(
                bind_client_tools(configured, task),
                task,
                scope,
                self.registry.run_step_budget,
                cost,
                context,
                previous=previous,
                keep=kept.append,
            )
        except Exception as error:  # nothing is saved: the run is over (K2)
            self.observers.run_raised(run, type(error).__name__, str(error))
            raise
        finally:
            self.running.pop(thread_id, None)
            self.traces.pop(thread_id, None)
        if kept:
            self.carried[thread_id] = Carried.of(agent, context, kept[0])
        self.events.run_finished(scope, 0, result)
        status = Finished(run_id=run_id, result=result)
        self.observers.run_finished(run, status)
        return status

    async def send_input(
        self, thread_id: str, message: JsonValue, *, kind: InputKind
    ) -> None:
        live = self.running.get(thread_id)
        if live is None or live.closed or live.stop is not None:
            raise NoActiveRun(f"Thread {thread_id!r} has no run accepting input")
        if not live.accepts_input:
            raise ValueError("This run's root brain has no fold_input hook")
        live.inputs.append((kind, message))

    async def cancel(self, thread_id: str) -> None:
        live = self.running.get(thread_id)
        if live is not None and not live.closed:
            live.stop = live.stop or "cancelled"

    def _stop_reason(self, scope: RunScope) -> StopReason | None:
        live = self.running[scope.thread_id]
        if (
            live.stop is None
            and live.deadline is not None
            and time.monotonic() >= live.deadline
        ):
            live.stop = "timeout"
        return live.stop

    def _save_stop(self, scope: RunScope, reason: StopReason) -> StopReason:
        live = self.running[scope.thread_id]
        live.stop = live.stop or reason
        return live.stop

    def _boundary(
        self, scope: RunScope, kinds: frozenset[str], finish: bool
    ) -> Boundary:
        live = self.running[scope.thread_id]
        stop = self._stop_reason(scope)
        messages = []
        if stop is None:
            messages = [message for kind, message in live.inputs if kind in kinds]
            live.inputs = [
                (kind, message) for kind, message in live.inputs if kind not in kinds
            ]
        live.closed = finish and not messages
        boundary = Boundary(messages=messages, stop=stop)
        if messages or stop is not None:
            self.observers.run_boundary(scope, boundary)
        return boundary

    def _previous(
        self, thread_id: str, agent: str, context: RunContext
    ) -> dict[str, JsonValue] | None:
        """The state a run of `agent` under `context` on the thread continues, or
        None (ADR 0095). Taken from the thread, so only this run's own end, if
        done, leaves one for the next."""
        return previous_state(self.carried.pop(thread_id, None), agent, context)

    def _runtime(
        self, agent: Agent, scope: RunScope, context: RunContext
    ) -> _PlainRuntime:
        return _PlainRuntime(self, agent, scope, context)

    async def _saved(
        self, scope: RunScope, body: Callable[[], Awaitable[JsonValue]]
    ) -> JsonValue:
        """Run once, in process, like the pin step: nothing is saved (R2)."""
        return await body()

    async def fork(
        self, thread_id: str, *, from_step: int, into: str | None = None
    ) -> RunStatus:
        """A new run on a new thread (`into`, or a new id) from the first
        `from_step` turns of the thread's latest run: E2's replay from step
        `from_step` of its recording, the rest live (S8, ADR 0122).

        Raises ValueError, before anything is written, for a thread with no
        recorded run, a step it never reached, or a thread that already has
        runs; ThreadBusy for an active target; KeyError for an agent the
        current code doesn't have.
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
        if self.backend is None:
            raise ValueError("A fork reads its source from the host's database")
        backend = self.backend
        events = backend.outbox.thread(thread_id)
        if not events:
            raise ValueError(f"Thread {thread_id!r} has no run to fork")
        source_run = events[-1].run_id
        recordings = backend.recordings
        started = recordings.started(source_run)
        if started is None:
            raise ValueError(f"Run {source_run!r} has no recording to fork from")
        check_fork_access(started.context, principal)
        steps: dict[tuple[str, ...], Recording] = {}
        for recording in recordings.run(source_run):
            known = steps.get(recording.path)
            if recording.thread_id == thread_id and (
                known is None or recording.attempt > known.attempt
            ):
                steps[recording.path] = recording
        made = turns(list(steps))
        if k > made:
            raise ValueError(f"Run {source_run!r} made {made} turn(s), not {k}")
        self.registry.agents[started.agent]
        self._validate_spend(started.context)
        run_cap(started.max_cost_usd, started.context)
        target = into or str(uuid4())
        if target in self.running:
            raise ThreadBusy(f"Thread {target!r} is already running")
        if backend.outbox.thread(target):
            raise ValueError(f"Thread {target!r} already has runs: fork into a new one")
        decided = (
            recordings.decisions(source_run)
            if isinstance(recordings, RunRecords)
            else []
        )
        source = ForkSource(thread_id=thread_id, run_id=source_run, from_step=k)
        served = _Served(
            from_step=k,
            steps={p: r for p, r in steps.items() if reusable(p, k)},
            asks={(d.path, d.approval_id): d for d in decided if reusable(d.path, k)},
            boundaries=ForkBoundaries(backend, source),
        )
        run_id = str(uuid4())
        forked(backend, source, target, run_id, started.context)
        self.serving[run_id] = served
        try:
            return await self._run(
                target,
                run_id,
                started.agent,
                started.task,
                started.max_cost_usd,
                started.context,
                started.previous,
            )
        finally:
            del self.serving[run_id]

    async def resume(
        self,
        thread_id: str,
        answers: Mapping[str, Decision | Choice],
        *,
        accept_new_version: bool = False,
    ) -> RunStatus:
        raise RuntimeError("PlainHost never pauses; there is no run to resume")


class _PlainRuntime(AgentRuntime):
    """Runs effects the kernel's gate already screened, through the wrapped ports.

    Each effect is a step whose first action is counting its attempt.
    """

    def __init__(
        self, host: PlainHost, agent: Agent, scope: RunScope, context: RunContext
    ):
        super().__init__(host, agent, scope, context)
        self.agents = host.agents
        self.human = host.human
        self.attempts = host.attempts
        self.observers = host.observers
        self.events = host.events
        self.spend_step = (
            None
            if host.spend is None
            else SpendStep(
                host.spend,
                context,
                settlement=self.model_accounting,
                save=host._saved,
                ask=self._ask_spend,
            )
        )
        self.window_metered = self.spend_step is not None
        if self.spend_step is not None:
            self.model.accounting = self.spend_step
        self.served = host.serving.get(scope.run_id)  # a fork's source (S8)
        if self.served is not None:
            self.fork_boundaries = self.served.boundaries

    async def _ask_spend(self, effect: AskHuman) -> EffectResult:
        [answer] = await self.ask([effect])
        return answer

    def _begin(self, effect_id: str) -> tuple[RunScope, int]:
        """The step's scope and attempt; without a store every step is attempt 1."""
        scope = child_scope(self.scope, effect_id)
        attempt = 1 if self.attempts is None else self.attempts.increment(scope)
        return scope, attempt

    def _recorded(self, effect_id: str, kind: str) -> Recording | None:
        """The source's recorded step a fork reuses at this effect, if any."""
        if self.served is None:
            return None
        return self.served.step(child_path(self.scope.path, effect_id), kind)

    async def llm(self, effect: CallLLM) -> ModelResult:
        self.model_turns += 1
        recorded = self._recorded(effect.effect_id, "model")
        if recorded is not None:  # the source's answer, with any lost-call charge
            result = EffectResult.model_validate(recorded.result)
            if result.error_kind is not None:
                kind = "retryable" if result.error_kind == "retryable" else "permanent"
                raise model_failure(kind, result.error or "", result.value)
            return model_result(result.value)
        scope, attempt = self._begin(effect.effect_id)
        return await self.model.run(effect, scope, attempt)

    async def tool(self, effect: CallTool) -> EffectResult:
        recorded = self._recorded(effect.effect_id, "tool")
        if recorded is not None:  # the result after the source's whole pipeline
            return EffectResult.model_validate(recorded.result)
        scope, attempt = self._begin(effect.effect_id)
        spec = self.specs[effect.call.name]
        return await self.tools.run(effect, scope, spec, attempt)

    async def agent(self, effect: RunAgent) -> EffectResult:
        scope, attempt = self._begin(effect.effect_id)
        return await self.agents.run(effect, scope, attempt, context=self.context)

    async def ask(self, effects: list[AskHuman]) -> list[EffectResult]:
        """Questions a fork reuses settle as the source's did; the rest are
        answered inline (`_ask`)."""
        settled: dict[str, EffectResult] = {}
        if self.served is not None:
            for effect in effects:
                path = child_path(self.scope.path, effect.effect_id)
                result = self.served.ask(path, effect)
                if result is not None:
                    settled[effect.effect_id] = result
        live = [effect for effect in effects if effect.effect_id not in settled]
        if live:
            settled |= {r.effect_id: r for r in await self._ask(live)}
        return [settled[effect.effect_id] for effect in effects]

    async def _ask(self, effects: list[AskHuman]) -> list[EffectResult]:
        """Questions answered inline, never a pause (R2); C2 rules via the desk.

        A question the human leaves unanswered (or answers with something that
        isn't a typed Decision) is asked again in the next round, as a pausing
        host would ask it in its next pause.
        """
        originals = {effect.effect_id: effect for effect in effects}
        watch = {}
        for effect in effects:
            watch[effect.effect_id] = EffectContext.at(*self._begin(effect.effect_id))
            self.observers.effect_started(watch[effect.effect_id], effect)
        now = time.time()
        open_ = [await self.desk.show(self.desk.stamp(e, now)) for e in effects]
        for effect in open_:  # each request's card (F9), as a pausing host writes it
            scope = child_scope(self.scope, effect.effect_id)
            self.events.asked(scope, effect.request)
        results: dict[str, EffectResult] = {}
        answers: Mapping[str, object] = {}
        asked = False
        while True:
            now = time.time()
            waiting = []
            for effect in open_:
                answer = answers.get(request_id(effect.request))
                reason = (
                    None
                    if self.control_host.replaying
                    else self.control_host._stop_reason(self.scope)
                )
                result = (
                    await self.desk.cancel(effect, reason)
                    if reason is not None
                    else await self.desk.decide(effect, answer, now)
                )
                if result is None:
                    waiting.append(effect)
                else:
                    results[effect.effect_id] = result
                    report_settled(
                        self.observers,
                        watch[effect.effect_id],
                        effect,
                        result,
                        now,
                        original=originals[effect.effect_id],
                    )
            if not waiting:
                return [results[effect.effect_id] for effect in effects]
            if asked and len(waiting) == len(open_):
                ids = [request_id(effect.request) for effect in waiting]
                raise FailClosed(f"HumanPort left approvals unanswered: {ids}")
            if self.human is None:
                raise FailClosed("PlainHost requires a HumanPort for AskHuman")
            for effect in waiting:
                request = effect.request
                self.observers.human_requested(watch[effect.effect_id], request)
                if not asked:  # asked again later rounds: not a new question
                    at = self.desk.asked_at(request)
                    self.observers.human_asked(watch[effect.effect_id], request, at)
            open_, asked = waiting, True
            request = asyncio.ensure_future(
                self.human.ask([effect.request for effect in open_])
            )
            stop = asyncio.create_task(self.control_host._wait_stop(self.scope))
            pending = [request, stop]
            try:
                ready, _ = await asyncio.wait(
                    pending, return_when=asyncio.FIRST_COMPLETED
                )
                answers = request.result() if stop not in ready else {}
            finally:
                for task in pending:
                    if not task.done():
                        task.cancel()
                await asyncio.gather(*pending, return_exceptions=True)

    def is_control_flow(self, exc: BaseException) -> bool:
        return False
