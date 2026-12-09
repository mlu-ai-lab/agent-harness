"""In-process execution with no checkpoints and inline human answers.

The whole run is one segment (R2 never pauses), so its AG-UI run is `<run_id>.0`:
RUN_STARTED when it starts, RUN_FINISHED when it ends (C5).
"""

import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from uuid import uuid4

from contract.approvals import ApprovalDesk
from contract.attempts import AttemptStore
from contract.pinning import Pinner
from kernel.agent import Agent, FailClosed, Registry
from kernel.brain import Pins
from kernel.effects import (
    AskHuman,
    CallLLM,
    CallTool,
    Decision,
    EffectResult,
    RunAgent,
)
from kernel.events import Events
from kernel.ids import RunScope, child_path
from kernel.observer import EffectContext, Observer, Observers, RunInfo
from kernel.ports import (
    ArgsValidator,
    EventSink,
    Finished,
    Host,
    HumanPort,
    ModelPort,
    ModelResult,
    RunStatus,
    ToolPort,
)
from kernel.steps import AgentStep, ModelStep, ToolStep, report_settled


class PlainHost(Host):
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
        database: Path | None = None,
    ):
        if pinner is None and any(
            agent.brain.skills for agent in registry.agents.values()
        ):
            raise FailClosed("Agents with skills need a Pinner (invariant 10)")
        self.registry = registry
        self.pinner = pinner
        self.model = model
        self.tools = tools
        self.human = human
        self.attempts = attempts
        self.observers = Observers(observers)
        self.events = Events(sink)
        self.agents = AgentStep(
            registry,
            runtime=self._runtime,
            pin=self._pin,
            validator=validator,
            observers=self.observers,
            events=self.events,
        )

    async def start(self, thread_id: str, agent: str, task: str) -> RunStatus:
        configured = self.registry.agents[agent]
        run_id = str(uuid4())
        scope = RunScope(thread_id=thread_id, run_id=run_id, path=())
        run = RunInfo(thread_id=thread_id, run_id=run_id, agent=agent)
        self.observers.run_started(run)
        self.events.run_started(scope, 0)
        result = await self.agents.start(
            configured, task, scope, self.registry.run_step_budget
        )
        self.events.run_finished(scope, 0, result)
        status = Finished(run_id=run_id, result=result)
        self.observers.run_finished(run, status)
        return status

    def _runtime(self, agent: Agent, scope: RunScope) -> _PlainRuntime:
        return _PlainRuntime(
            agent,
            scope,
            self.model,
            self.tools,
            self.human,
            self.attempts,
            self.agents,
            self.observers,
            self.events,
        )

    async def _pin(self, scope: RunScope, skills: Sequence[str]) -> Pins:
        """The pin step at `scope` (`<agent path>/pin`), before `brain.start` (C3)."""
        if self.pinner is None:
            return Pins()
        pins = self.pinner.pin(scope, skills)
        self.events.pinned(scope, pins)
        return pins

    async def resume(
        self, thread_id: str, answers: Mapping[str, Decision]
    ) -> RunStatus:
        raise RuntimeError("PlainHost never pauses; there is no run to resume")


class _PlainRuntime:
    """Runs effects the kernel's gate already screened, through the wrapped ports.

    Each effect is a step whose first action is counting its attempt.
    """

    def __init__(
        self,
        agent: Agent,
        scope: RunScope,
        model: ModelPort,
        tools: ToolPort,
        human: HumanPort | None,
        attempts: AttemptStore | None,
        agents: AgentStep,
        observers: Observers,
        events: Events,
    ):
        self.specs = {tool.name: tool for tool in agent.brain.tools}
        self.agents = agents
        self.scope = scope
        self.model = ModelStep(model, agent.extensions, observers, events, agent.brain)
        self.tools = ToolStep(tools, agent.extensions, observers, events)
        self.human = human
        self.attempts = attempts
        self.observers = observers
        self.desk = ApprovalDesk.of(agent.extensions, agent.brain.tools)

    def _begin(self, effect_id: str) -> tuple[RunScope, int]:
        """The step's scope and attempt; without a store every step is attempt 1."""
        scope = self.scope.model_copy(
            update={"path": child_path(self.scope.path, effect_id)}
        )
        attempt = 1 if self.attempts is None else self.attempts.increment(scope)
        return scope, attempt

    async def llm(self, effect: CallLLM) -> ModelResult:
        scope, attempt = self._begin(effect.effect_id)
        return await self.model.run(effect, scope, attempt)

    async def tool(self, effect: CallTool) -> EffectResult:
        scope, attempt = self._begin(effect.effect_id)
        spec = self.specs[effect.call.name]
        return await self.tools.run(effect, scope, spec, attempt)

    async def agent(self, effect: RunAgent) -> EffectResult:
        scope, attempt = self._begin(effect.effect_id)
        return await self.agents.run(effect, scope, attempt)

    async def ask(self, effects: list[AskHuman]) -> list[EffectResult]:
        """Questions answered inline, never a pause (R2); C2 rules via the desk.

        A question the human leaves unanswered (or answers with something that
        isn't a typed Decision) is asked again in the next round, as a pausing
        host would ask it in its next pause.
        """
        if self.human is None:
            raise FailClosed("PlainHost requires a HumanPort for AskHuman")
        watch = {}
        for effect in effects:
            watch[effect.effect_id] = EffectContext.at(*self._begin(effect.effect_id))
            self.observers.effect_started(watch[effect.effect_id], effect)
        now = time.time()
        open_ = [self.desk.stamp(effect, now) for effect in effects]
        results: dict[str, EffectResult] = {}
        answers: Mapping[str, object] = {}
        asked = False
        while True:
            now = time.time()
            waiting = []
            for effect in open_:
                answer = answers.get(effect.request.approval_id)
                result = self.desk.settle(effect, answer, now)
                if result is None:
                    waiting.append(effect)
                else:
                    results[effect.effect_id] = result
                    report_settled(
                        self.observers, watch[effect.effect_id], effect, result
                    )
            if not waiting:
                return [results[effect.effect_id] for effect in effects]
            if asked and len(waiting) == len(open_):
                ids = [effect.request.approval_id for effect in waiting]
                raise FailClosed(f"HumanPort left approvals unanswered: {ids}")
            open_, asked = waiting, True
            for effect in open_:
                self.observers.human_requested(watch[effect.effect_id], effect.request)
            answers = await self.human.ask([effect.request for effect in open_])

    def is_control_flow(self, exc: BaseException) -> bool:
        return False
