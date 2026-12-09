"""Ticket #2: kernel behavior through its public seams."""

import asyncio

import pytest

from kernel.agent import FailClosed, Registry, make_agent
from kernel.batch import BrainError, DuplicateEffectId, run_batch
from kernel.effects import (
    ApprovalRequest,
    AskHuman,
    CallLLM,
    Done,
    EffectResult,
    ModelFailure,
)
from kernel.ids import RunScope, agent_id, ask_id, child_path, llm_id, tool_id
from runtimes.plain import PlainHost
from tests.support import (
    AutoHuman,
    ScriptBrain,
    ScriptedModel,
    Tools,
    call,
    response,
    spec,
)


def test_positional_identity_keeps_model_ids_out_of_paths():
    assert llm_id(2) == "llm:2"
    assert tool_id(2, 1) == "tool:2.1"
    assert agent_id(2, 1) == "agent:2.1"
    assert ask_id("tool:2.1", 0) == "tool:2.1/ask:0"
    assert child_path(("agent:0.1",), "tool:2.1") == ("agent:0.1", "tool:2.1")


def test_effect_status_and_model_failure_preserve_error_data():
    assert EffectResult(effect_id="tool:0.0").status == "ok"
    assert (
        EffectResult(
            effect_id="tool:0.0", error_kind="unknown_outcome", error="lost reply"
        ).status
        == "unknown"
    )
    failure = ModelFailure("retryable", "unavailable")
    assert failure.kind == "retryable"
    assert str(failure) == "unavailable"


async def test_batch_registers_in_order_joins_concurrently_and_asks_last():
    started, finished = [], []
    ready = asyncio.Event()

    class Runtime:
        def tool(self, effect):
            started.append(effect.effect_id)

            async def work():
                if effect.effect_id == "tool:0.0":
                    await ready.wait()
                else:
                    ready.set()
                finished.append(effect.effect_id)
                return EffectResult(effect_id=effect.effect_id, value=effect.effect_id)

            return work()

        async def ask(self, effects):
            assert finished == ["tool:0.1", "tool:0.0"]
            return [
                EffectResult(effect_id=effect.effect_id, value=True)
                for effect in effects
            ]

    human = AskHuman(
        effect_id="ask:0",
        request=ApprovalRequest(
            approval_id="approval",
            scope=RunScope(thread_id="t", run_id="r", path=()),
            target_call_id="call_0",
            tool="echo",
            args={},
            args_hash="hash",
        ),
    )
    results = await asyncio.wait_for(
        run_batch([human, call(), call(effect_id="tool:0.1")], Runtime()), 2
    )
    assert started == ["tool:0.0", "tool:0.1"]
    assert [r.effect_id for r in results] == ["ask:0", "tool:0.0", "tool:0.1"]


async def test_batch_validates_whole_batch_before_starting_effects():
    class Runtime:
        def tool(self, effect):
            pytest.fail("duplicate batch must not start any tool")

    with pytest.raises(DuplicateEffectId):
        await run_batch([call(), call()], Runtime())


@pytest.mark.parametrize("value", [object(), float("nan")])
async def test_batch_rejects_non_json_results(value):
    class Runtime:
        async def tool(self, effect):
            return EffectResult.model_construct(effect_id=effect.effect_id, value=value)

    with pytest.raises(BrainError):
        await run_batch([call()], Runtime())


async def test_plain_host_runs_model_and_human_effects_inline():
    class Brain(ScriptBrain):
        def decide(self, state):
            if state.turn == 2:
                return [Done(answer=state.results)]
            return super().decide(state)

    request = ApprovalRequest(
        approval_id="approval",
        scope=RunScope(thread_id="t", run_id="r", path=()),
        target_call_id="question",
        tool="question",
        args={},
        args_hash="hash",
    )
    brain = Brain(
        [
            [CallLLM(effect_id="llm:0", messages=[{"opaque": True}])],
            [AskHuman(effect_id="ask:1", request=request)],
        ]
    )
    model = ScriptedModel({("llm:0",): response("hello")})
    human = AutoHuman()
    agent = make_agent(brain)
    host = PlainHost(
        Registry({brain.name: agent}, 500), model=model, tools=Tools(), human=human
    )
    outcome = await host.start("t", brain.name, "task")
    assert outcome.result.status == "done"
    assert outcome.result.steps == 2
    assert outcome.result.answer[0]["value"]["message"] == response("hello").message
    assert outcome.result.answer[1]["value"]["approved"] is True
    assert model.requests[0].path == ("llm:0",)
    with pytest.raises(RuntimeError, match="never pauses"):
        await host.resume("t", {})


async def test_plain_tools_validate_and_return_results_through_the_loop():
    class Validator:
        def validate(self, schema, args):
            return (
                [] if isinstance(args.get("value"), str) else ["value must be a string"]
            )

    brain = ScriptBrain(
        [
            [
                call(args={"value": "first"}),
                call(effect_id="tool:0.1", args={"value": "second"}),
            ],
            [call(effect_id="tool:1.0", args={"value": 3})],
        ],
        tools=[spec()],
    )
    tools = Tools(lambda call, ctx: call.args["value"])
    agent = make_agent(brain)
    host = PlainHost(
        Registry({brain.name: agent}, 500),
        model=ScriptedModel({}),
        tools=tools,
        validator=Validator(),
    )
    result = await host.start("thread", brain.name, "task")
    assert result.result.status == "done"
    assert [r.value for r in brain.folded[0]] == ["first", "second"]
    assert brain.folded[1][0].error_kind == "invalid_args"
    assert len(tools.calls) == 2
    assert [ctx.scope.path for _, ctx in tools.calls] == [("tool:0.0",), ("tool:0.1",)]
    assert all(ctx.scope.run_id == result.run_id for _, ctx in tools.calls)


async def test_plain_tools_refuse_to_run_without_argument_validation():
    brain = ScriptBrain([[call()]], tools=[spec()])
    tools = Tools()
    host = PlainHost(
        Registry({brain.name: make_agent(brain)}, 500),
        model=ScriptedModel({}),
        tools=tools,
    )
    with pytest.raises(FailClosed, match="ArgsValidator"):
        await host.start("t", brain.name, "task")
    assert tools.calls == []


@pytest.mark.parametrize("max_steps,budget", [(2, 500), (50, 2)])
async def test_plain_loop_stops_when_its_step_budget_is_spent(max_steps, budget):
    brain = ScriptBrain([[] for _ in range(3)])
    host = PlainHost(
        Registry({brain.name: make_agent(brain, max_steps=max_steps)}, budget),
        model=ScriptedModel({}),
        tools=Tools(),
    )
    result = await host.start("t", brain.name, "task")
    assert result.result.status == "stopped"
    assert result.result.steps == 2


async def test_batch_joins_registered_siblings_when_registration_raises():
    finished = []

    class Runtime:
        def tool(self, effect):
            if effect.effect_id == "tool:0.1":
                raise RuntimeError("registration failed")

            async def work():
                await asyncio.sleep(0)
                finished.append(effect.effect_id)
                return EffectResult(effect_id=effect.effect_id)

            return work()

    with pytest.raises(RuntimeError, match="registration failed"):
        await run_batch([call(), call(effect_id="tool:0.1")], Runtime())
    assert finished == ["tool:0.0"]


async def test_batch_joins_siblings_when_an_effect_raises_control_flow():
    finished = []

    class Pause(BaseException):
        pass

    class Runtime:
        async def tool(self, effect):
            if effect.effect_id == "tool:0.0":
                raise Pause()
            await asyncio.sleep(0)
            finished.append(effect.effect_id)
            return EffectResult(effect_id=effect.effect_id)

        def is_control_flow(self, exc):
            return isinstance(exc, Pause)

    with pytest.raises(Pause):
        await run_batch([call(), call(effect_id="tool:0.1")], Runtime())
    assert finished == ["tool:0.1"]
