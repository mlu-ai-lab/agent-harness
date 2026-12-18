"""In-process execution with no checkpoints and inline human answers.

The whole run is one segment (R2 never pauses), so its AG-UI run is `<run_id>.0`:
RUN_STARTED when it starts, RUN_FINISHED when it ends (C5).

A thread's runs continue one transcript (ADR 0095), in this host's memory: a
run that ends done leaves its root's final state for the thread, and the next
run of the same agent for the same actor starts from it. Any other end, a raise
included, leaves nothing to go on from.
"""

import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from pathlib import Path
from uuid import uuid4

from pydantic import JsonValue

from contract.attempts import AttemptStore
from contract.pinning import Pinner
from contract.runs import Carried, previous_state
from kernel.agent import Agent, FailClosed, Registry, run_cap
from kernel.approval import request_id
from kernel.context import CredentialResolver, RunContext
from kernel.effects import (
    AskHuman,
    CallLLM,
    CallTool,
    Choice,
    Decision,
    EffectResult,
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
    RunStatus,
    SpendGuard,
    ToolPort,
)
from kernel.spend import SpendStep
from kernel.steps import report_settled
from runtimes.wiring import AgentRuntime, HostBase, new_trace_id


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
        database: Path | str | None = None,  # unused: nothing is saved
        credentials: CredentialResolver | None = None,
        spend: SpendGuard | None = None,
    ):
        self.human = human
        # Each thread's carried state, in this process only (ADR 0095).
        self.carried: dict[str, Carried] = {}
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
        task: str,
        *,
        max_cost_usd: float | None = None,
        context: RunContext | None = None,
        timeout_s: float | None = None,
    ) -> RunStatus:
        if timeout_s is not None:
            raise NotImplementedError("#177: Host.start(timeout_s) (K10)")
        context = context or RunContext()
        self._validate_spend(context)
        cost = run_cap(max_cost_usd, context)
        configured = self.registry.agents[agent]
        run_id = str(uuid4())
        scope = RunScope(thread_id=thread_id, run_id=run_id, path=())
        run = RunInfo(thread_id=thread_id, run_id=run_id, agent=agent, context=context)
        previous = self._previous(thread_id, agent, context)
        self.versions.begin(thread_id, run_id)
        self.traces[thread_id] = new_trace_id()  # nothing is saved (R2)
        self.observers.run_started(run)
        if previous is not None:
            self.observers.run_continues(run, previous)
        self.observers.run_input(run, task, max_cost_usd)
        self.events.run_started(scope, 0)
        kept: list[dict[str, JsonValue]] = []
        try:
            result = await self.agents.start(
                configured,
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
            self.traces.pop(thread_id, None)
        if kept:
            self.carried[thread_id] = Carried.of(agent, context, kept[0])
        self.events.run_finished(scope, 0, result)
        status = Finished(run_id=run_id, result=result)
        self.observers.run_finished(run, status)
        return status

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

    async def fork(self, thread_id: str, *, from_step: int) -> RunStatus:
        """A new run on a new thread from the first `from_step` turns (PlainHost saves no steps: E2's replay from step `from_step` of the run's recording)."""
        raise NotImplementedError("#51: Host.fork (S8)")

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
            else SpendStep(host.spend, context, save=host._saved, ask=self._ask_spend)
        )
        self.window_metered = self.spend_step is not None

    async def _ask_spend(self, effect: AskHuman) -> EffectResult:
        [answer] = await self.ask([effect])
        return answer

    def _begin(self, effect_id: str) -> tuple[RunScope, int]:
        """The step's scope and attempt; without a store every step is attempt 1."""
        scope = child_scope(self.scope, effect_id)
        attempt = 1 if self.attempts is None else self.attempts.increment(scope)
        return scope, attempt

    async def llm(self, effect: CallLLM) -> ModelResult:
        scope, attempt = self._begin(effect.effect_id)
        return await self.model.run(effect, scope, attempt, spend=self.spend_step)

    async def tool(self, effect: CallTool) -> EffectResult:
        scope, attempt = self._begin(effect.effect_id)
        spec = self.specs[effect.call.name]
        return await self.tools.run(effect, scope, spec, attempt)

    async def agent(self, effect: RunAgent) -> EffectResult:
        scope, attempt = self._begin(effect.effect_id)
        return await self.agents.run(effect, scope, attempt, context=self.context)

    async def ask(self, effects: list[AskHuman]) -> list[EffectResult]:
        """Questions answered inline, never a pause (R2); C2 rules via the desk.

        A question the human leaves unanswered (or answers with something that
        isn't a typed Decision) is asked again in the next round, as a pausing
        host would ask it in its next pause.
        """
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
                result = await self.desk.decide(effect, answer, now)
                if result is None:
                    waiting.append(effect)
                else:
                    results[effect.effect_id] = result
                    report_settled(
                        self.observers, watch[effect.effect_id], effect, result, now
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
            answers = await self.human.ask([effect.request for effect in open_])

    def is_control_flow(self, exc: BaseException) -> bool:
        return False
