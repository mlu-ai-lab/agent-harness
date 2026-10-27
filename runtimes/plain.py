"""In-process execution with no checkpoints and inline human answers."""

import json
from collections.abc import Mapping, Sequence
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

from contract.attempts import AttemptStore
from contract.pinning import Pinner
from kernel.agent import Agent, FailClosed, Registry, run_agent
from kernel.brain import Pins
from kernel.effects import AskHuman, CallLLM, CallTool, Decision, EffectResult, RunAgent, ToolFailure
from kernel.ids import RunScope, child_path
from kernel.observer import Observer
from kernel.ports import (
    ArgsValidator, EventSink, Finished, Host, HumanPort, ModelPort, ModelRequest,
    ModelResult, RunStatus, ToolContext, ToolPort,
)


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
        if sink is not None or pinner is not None or attempts is not None or observers:
            raise NotImplementedError("Events, pinning and observers belong to later tickets")
        self.registry = registry
        self.model = model
        self.tools = tools
        self.human = human
        self.validator = validator

    async def start(self, thread_id: str, agent: str, task: str) -> RunStatus:
        configured = self.registry.agents[agent]
        if configured.extensions:
            raise NotImplementedError("Extension execution belongs to the pipeline ticket")
        run_id = str(uuid4())
        rt = _PlainRuntime(
            configured, RunScope(thread_id=thread_id, run_id=run_id, path=()),
            self.model, self.tools, self.human, self.validator,
        )
        result = await run_agent(configured, task, Pins(), rt, budget=self.registry.run_step_budget)
        return Finished(run_id=run_id, result=result)

    async def resume(self, thread_id: str, answers: Mapping[str, Decision]) -> RunStatus:
        raise RuntimeError("PlainHost never pauses; there is no run to resume")


class _PlainRuntime:
    def __init__(self, agent: Agent, scope: RunScope, model: ModelPort, tools: ToolPort,
                 human: HumanPort | None, validator: ArgsValidator | None):
        self.configured = agent
        self.scope = scope
        self.model = model
        self.tools = tools
        self.human = human
        self.validator = validator

    async def llm(self, effect: CallLLM) -> ModelResult:
        return await self.model.complete(ModelRequest(
            path=child_path(self.scope.path, effect.effect_id), messages=effect.messages,
            tools=effect.tools, settings=effect.settings,
        ))

    async def tool(self, effect: CallTool) -> EffectResult:
        spec = next((tool for tool in self.configured.brain.tools if tool.name == effect.call.name), None)
        if spec is None:
            return EffectResult(effect_id=effect.effect_id, error_kind="invalid_args", error="Unknown tool")
        if spec.risk != "read" or spec.requires_approval:
            raise FailClosed("Tool guarantees are not yet wired into PlainHost")
        if self.validator is None:
            raise FailClosed("Tool calls require an ArgsValidator")
        errors = self.validator.validate(spec.input_schema, effect.call.args)
        if errors:
            return EffectResult(effect_id=effect.effect_id, error_kind="invalid_args", error="; ".join(errors))
        scope = self.scope.model_copy(update={"path": child_path(self.scope.path, effect.effect_id)})
        key = sha256(json.dumps([scope.thread_id, scope.run_id, list(scope.path)],
                               separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()
        try:
            value = await self.tools.run(effect.call, ToolContext(
                scope=scope, idempotency_key=key, attempt=1, spec=spec,
            ))
        except ToolFailure as exc:
            return EffectResult(effect_id=effect.effect_id, error_kind=exc.kind, error=str(exc))
        try:
            json.dumps(value, allow_nan=False)
            return EffectResult(effect_id=effect.effect_id, value=value)
        except (TypeError, ValueError):
            return EffectResult(effect_id=effect.effect_id, error_kind="permanent", error="non-JSON result")

    async def agent(self, effect: RunAgent) -> EffectResult:
        raise NotImplementedError("Sub-agents belong to ticket #6")

    async def ask(self, effects: list[AskHuman]) -> list[EffectResult]:
        if self.human is None:
            raise FailClosed("PlainHost requires a HumanPort for AskHuman")
        answers = await self.human.ask([effect.request for effect in effects])
        return [EffectResult(effect_id=effect.effect_id,
                             value=answers[effect.request.approval_id].model_dump(mode="json"))
                for effect in effects]

    def is_control_flow(self, exc: BaseException) -> bool:
        return False
