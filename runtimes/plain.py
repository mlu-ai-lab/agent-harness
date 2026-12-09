"""In-process execution with no checkpoints and inline human answers."""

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
from kernel.ids import RunScope, child_path
from kernel.observer import Observer
from kernel.pipeline import compose
from kernel.ports import (
    ArgsValidator,
    EventSink,
    Finished,
    Host,
    HumanPort,
    ModelPort,
    ModelRequest,
    ModelResult,
    RunStatus,
    ToolPort,
)
from kernel.steps import AgentStep, ToolStep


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
        if sink is not None or observers:
            raise NotImplementedError("Events and observers belong to later tickets")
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
        self.agents = AgentStep(
            registry, runtime=self._runtime, pin=self._pin, validator=validator
        )

    async def start(self, thread_id: str, agent: str, task: str) -> RunStatus:
        run_id = str(uuid4())
        scope = RunScope(thread_id=thread_id, run_id=run_id, path=())
        result = await self.agents.start(
            self.registry.agents[agent], task, scope, self.registry.run_step_budget
        )
        return Finished(run_id=run_id, result=result)

    def _runtime(self, agent: Agent, scope: RunScope) -> _PlainRuntime:
        return _PlainRuntime(
            agent, scope, self.model, self.tools, self.human, self.attempts, self.agents
        )

    async def _pin(self, scope: RunScope, skills: Sequence[str]) -> Pins:
        """The pin step at `scope` (`<agent path>/pin`), before `brain.start` (C3)."""
        if self.pinner is None:
            return Pins()
        return self.pinner.pin(scope, skills)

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
    ):
        self.specs = {tool.name: tool for tool in agent.brain.tools}
        self.agents = agents
        self.scope = scope
        self.model = compose(list(agent.extensions)).wrap_model(model)
        self.tools = ToolStep(tools, agent.extensions)
        self.human = human
        self.attempts = attempts
        self.desk = ApprovalDesk.of(agent.extensions, agent.brain.tools)

    def _begin(self, effect_id: str) -> tuple[RunScope, int]:
        """The step's scope and attempt; without a store every step is attempt 1."""
        scope = self.scope.model_copy(
            update={"path": child_path(self.scope.path, effect_id)}
        )
        attempt = 1 if self.attempts is None else self.attempts.increment(scope)
        return scope, attempt

    async def llm(self, effect: CallLLM) -> ModelResult:
        scope, _ = self._begin(effect.effect_id)
        return await self.model.complete(
            ModelRequest(
                path=scope.path,
                messages=effect.messages,
                tools=effect.tools,
                settings=effect.settings,
            )
        )

    async def tool(self, effect: CallTool) -> EffectResult:
        scope, attempt = self._begin(effect.effect_id)
        spec = self.specs[effect.call.name]
        return await self.tools.run(effect, scope, spec, attempt)

    async def agent(self, effect: RunAgent) -> EffectResult:
        scope, _ = self._begin(effect.effect_id)
        return await self.agents.run(effect, scope)

    async def ask(self, effects: list[AskHuman]) -> list[EffectResult]:
        """Questions answered inline, never a pause (R2); C2 rules via the desk.

        A question the human leaves unanswered (or answers with something that
        isn't a typed Decision) is asked again in the next round, as a pausing
        host would ask it in its next pause.
        """
        if self.human is None:
            raise FailClosed("PlainHost requires a HumanPort for AskHuman")
        for effect in effects:
            self._begin(effect.effect_id)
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
            if not waiting:
                return [results[effect.effect_id] for effect in effects]
            if asked and len(waiting) == len(open_):
                ids = [effect.request.approval_id for effect in waiting]
                raise FailClosed(f"HumanPort left approvals unanswered: {ids}")
            open_, asked = waiting, True
            answers = await self.human.ask([effect.request for effect in open_])

    def is_control_flow(self, exc: BaseException) -> bool:
        return False
