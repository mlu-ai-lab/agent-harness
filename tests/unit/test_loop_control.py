"""Ticket #32: ToolLoopBrain's override points, and custom brains mixed with it."""

from typing import ClassVar

import pytest
from pydantic import BaseModel

from agents.messages import Msg, TextPart
from agents.toolloop import FINAL_ANSWER, Planned, ToolLoopBrain, delegate_spec
from contract.events import Shown
from kernel.agent import build_registry, make_agent
from kernel.brain import Pins
from kernel.effects import (
    AgentResult,
    CallTool,
    Done,
    EffectResult,
    RunAgent,
    ToolCall,
)
from ports.jsonschema import JsonSchemaValidator
from runtimes.langgraph import LangGraphHost
from runtimes.plain import PlainHost
from tests.support import (
    ScriptedModel,
    Tools,
    model_turn,
    response,
    spec,
    stores,
    text,
)


def ok(effects, value="ok"):
    return [EffectResult(effect_id=e.effect_id, value=value) for e in effects]


def view(llm):
    return [Msg.model_validate(m) for m in llm.messages]


# Override points ---------------------------------------------------------------


class KeepRecent(ToolLoopBrain):
    """Sends the system message, the task and only the last two messages."""

    def model_view(self, state):
        system, task, *rest = super().model_view(state)
        return [system, task, *rest[-2:]]


def test_model_view_override_decides_what_the_model_is_sent():
    b = KeepRecent("a", "Be brief.", [spec("echo")])
    state = b.start("find it", Pins())
    state, effects = model_turn(b, state, calls=[("c0", "echo", {"value": "1"})])
    state = b.fold(state, effects, ok(effects, "first"))
    state, effects = model_turn(b, state, calls=[("c1", "echo", {"value": "2"})])
    state = b.fold(state, effects, ok(effects, "second"))
    [llm] = b.decide(state)
    assert llm.effect_id == "llm:2"
    sent = view(llm)
    assert [m.role for m in sent] == ["system", "user", "assistant", "tool"]
    assert text(sent[1]) == "find it"
    assert sent[2].parts[0].id == "c1"
    assert text(sent[3]) == "second"


class AnswersClock(ToolLoopBrain):
    """Answers `clock` itself; every other call is planned as usual."""

    def plan_call(self, turn, index, call):
        if call.name == "clock":
            return Planned(call, reply="12:00")
        return super().plan_call(turn, index, call)


def test_plan_call_override_turns_a_call_into_the_brains_own_reply():
    b = AnswersClock("a", "p", [spec("echo"), spec("clock")])
    calls = [("c0", "clock", {}), ("c1", "echo", {"value": "x"})]
    state, effects = model_turn(b, b.start("t", Pins()), calls=calls)
    assert effects == [
        CallTool(effect_id="tool:0.1", call=ToolCall(id="c1", name="echo", args={"value": "x"}))
    ]  # fmt: skip
    state = b.fold(state, effects, ok(effects, "echoed"))
    [llm] = b.decide(state)
    tools = [r for m in view(llm) if m.role == "tool" for r in m.parts]
    assert [(r.call_id, text(r)) for r in tools] == [
        ("c0", "12:00"),
        ("c1", "echoed"),
    ]
    shown = Shown.model_validate(b.show("llm:0", response(calls=calls).message))
    assert [c.effect_id for c in shown.calls] == ["tool:0.1"]


def test_a_turn_the_brain_answers_entirely_goes_straight_back_to_the_model():
    b = AnswersClock("a", "p", [spec("clock")])
    _, decision = model_turn(b, b.start("t", Pins()), calls=[("c0", "clock", {})])
    [llm] = decision
    assert llm.effect_id == "llm:1"
    assert text(view(llm)[-1]) == "12:00"


class Truncated(ToolLoopBrain):
    """Cuts every tool message to `limit` characters."""

    limit = 5

    def render_result(self, effect, result):
        text = super().render_result(effect, result)
        if len(text) <= self.limit:
            return text
        return text[: self.limit] + " [truncated]"


def test_render_result_override_shapes_the_tool_message():
    b = Truncated("a", "p", [spec("echo"), delegate_spec("ask", "Ask")], delegates={"ask": "helper"})  # fmt: skip
    calls = [("c0", "echo", {}), ("c1", "ask", {"task": "dig"}), ("c2", "echo", {})]
    state, effects = model_turn(b, b.start("t", Pins()), calls=calls)
    done = AgentResult(status="done", answer="helper's long answer", steps=1)
    results = [
        EffectResult(effect_id="tool:0.0", value="abcdefghij"),
        EffectResult(effect_id="agent:0.1", value=done.model_dump(mode="json")),
        EffectResult(effect_id="tool:0.2", value="tiny"),
    ]
    state = b.fold(state, effects, results)
    [llm] = b.decide(state)
    assert [text(r) for m in view(llm) if m.role == "tool" for r in m.parts] == [
        "abcde [truncated]",
        "helpe [truncated]",
        "tiny",
    ]


class InsistOnFinalAnswer(ToolLoopBrain):
    """A text-only reply doesn't end the run: the model is asked to call final_answer."""

    def on_text_reply(self, state, reply):
        nudge = Msg(
            role="user", parts=[TextPart(text=f"Call {FINAL_ANSWER} to finish.")]
        )
        return state.model_copy(update={"messages": [*state.messages, nudge]})


def test_on_text_reply_override_keeps_the_run_going():
    b = InsistOnFinalAnswer("a", "p", [spec("echo")])
    state, decision = model_turn(b, b.start("t", Pins()), text="I think 42")
    [llm] = decision
    assert llm.effect_id == "llm:1"
    sent = view(llm)
    assert [text(m) for m in sent[-2:]] == ["I think 42", "Call final_answer to finish."]  # fmt: skip
    _, decision = model_turn(b, state, calls=[("c0", FINAL_ANSWER, {"answer": "42"})])
    assert decision == [Done(answer="42")]


class MaxTurns(ToolLoopBrain):
    """Ends the run right after the second model reply, without running its calls."""

    max_turns = 2

    def stop(self, state):
        if state.answer is None and state.turn >= self.max_turns:
            return Done(answer="Out of turns.")
        return super().stop(state)


def test_stop_override_ends_the_run():
    b = MaxTurns("a", "p", [spec("echo")])
    state, effects = model_turn(b, b.start("t", Pins()), calls=[("c0", "echo", {})])
    assert [e.effect_id for e in effects] == ["tool:0.0"]
    state = b.fold(state, effects, ok(effects))
    _, decision = model_turn(b, state, calls=[("c1", "echo", {})])
    assert decision == [Done(answer="Out of turns.")]


def test_stop_override_keeps_the_default_answer_before_the_limit():
    b = MaxTurns("a", "p", [spec("echo")])
    _, decision = model_turn(
        b, b.start("t", Pins()), calls=[("c0", FINAL_ANSWER, {"answer": "done early"})]
    )
    assert decision == [Done(answer="done early")]


def test_the_next_run_answers_calls_left_pending_by_stop():
    brain = MaxTurns("a", "p", [spec("echo")])
    state, effects = model_turn(
        brain, brain.start("first", Pins()), calls=[("c0", "echo", {})]
    )
    state = brain.fold(state, effects, ok(effects, "echoed"))
    stopped, decision = model_turn(
        brain, state, calls=[("c1", "echo", {}), ("c2", FINAL_ANSWER, {"answer": "42"})]
    )
    assert decision == [Done(answer="Out of turns.")]

    continued = brain.continue_thread(stopped, "next", Pins())
    [llm] = brain.decide(continued)
    sent = view(llm)
    assert sent[1:-2] == stopped.messages
    assert stopped.messages[-1].role == "assistant"
    assert sent[-2].role == "tool"
    assert [(part.call_id, part.is_error) for part in sent[-2].parts] == [
        ("c1", True),
        ("c2", True),
    ]
    assert sent[-1] == Msg(role="user", parts=[TextPart(text="next")])


# Custom brains mixed with ToolLoopBrain ------------------------------------------


class Relay(BaseModel):
    v: int = 1
    task: str = ""
    answer: str | None = None


class RelayBrain:
    """A hand-written Brain, no model: passes its task to one tool or one sub-agent,
    then answers with what came back."""

    State = Relay
    skills = ()
    upgrades: ClassVar[dict] = {}

    def __init__(self, name, *, tool=None, delegate=None):
        self.name = name
        self.tools = [spec(tool)] if tool else []
        self.delegates = {"ask": delegate} if delegate else {}

    def start(self, task, pins):
        return Relay(task=task)

    def decide(self, state):
        if state.answer is not None:
            return [Done(answer=state.answer)]
        if self.delegates:
            agent = self.delegates["ask"]
            return [RunAgent(effect_id="agent:0.0", agent=agent, task=state.task)]
        call = ToolCall(id="c0", name=self.tools[0].name, args={"value": state.task})
        return [CallTool(effect_id="tool:0.0", call=call)]

    def fold(self, state, effects, results):
        [result] = results
        value = result.value
        if isinstance(effects[0], RunAgent):
            value = AgentResult.model_validate(value).answer
        return state.model_copy(update={"answer": f"{self.name} relayed: {value}"})


def last_tool_message(request):
    return text([m for m in request.messages if m["role"] == "tool"][-1])


def finish(prefix):
    """A model turn that answers with `prefix` and the last tool message."""
    return lambda request: response(
        calls=[("cf", FINAL_ANSWER, {"answer": prefix + last_tool_message(request)})]
    )


SCRIPT = {
    # lead (ToolLoopBrain) delegates to relay (custom), which calls echo.
    ("llm:0",): response(calls=[("c0", "ask_relay", {"task": "ping"})]),
    ("llm:1",): finish("lead heard: "),
    # boss (custom) delegates to worker (ToolLoopBrain), which calls echo.
    ("agent:0.0", "llm:0"): response(calls=[("c0", "echo", {"value": "x"})]),
    ("agent:0.0", "llm:1"): finish("worker got "),
}


def mixed_host(tmp_path, runtime, model, tools):
    """One registry: ToolLoopBrain and custom brains as parents and sub-agents."""
    registry = build_registry(
        [
            make_agent(
                ToolLoopBrain(
                    "lead",
                    "Delegate.",
                    [delegate_spec("ask_relay", "Ask the relay")],
                    delegates={"ask_relay": "relay"},
                )
            ),
            make_agent(RelayBrain("relay", tool="echo")),
            make_agent(RelayBrain("boss", delegate="worker")),
            make_agent(ToolLoopBrain("worker", "Use echo.", [spec("echo")])),
        ]
    )
    cls = PlainHost if runtime == "plain" else LangGraphHost
    return cls(
        registry,
        model=model,
        tools=tools,
        validator=JsonSchemaValidator(),
        database=stores(tmp_path).database,
    )


@pytest.mark.parametrize("runtime", ["plain", "langgraph"])
async def test_custom_brain_sub_agent_under_a_tool_loop_parent(tmp_path, runtime):
    model, tools = ScriptedModel(SCRIPT), Tools("pong")
    status = await mixed_host(tmp_path, runtime, model, tools).start("t", "lead", "go")
    assert status.result.status == "done"
    assert status.result.answer == "lead heard: relay relayed: pong"
    assert [(c.args, ctx.scope.path) for c, ctx in tools.calls] == [
        ({"value": "ping"}, ("agent:0.0", "tool:0.0"))
    ]
    assert [r.path for r in model.requests] == [("llm:0",), ("llm:1",)]


@pytest.mark.parametrize("runtime", ["plain", "langgraph"])
async def test_tool_loop_sub_agent_under_a_custom_parent(tmp_path, runtime):
    model, tools = ScriptedModel(SCRIPT), Tools("pong")
    status = await mixed_host(tmp_path, runtime, model, tools).start("t", "boss", "go")
    assert status.result.status == "done"
    assert status.result.answer == "boss relayed: worker got pong"
    assert [ctx.scope.path for _, ctx in tools.calls] == [("agent:0.0", "tool:0.0")]
    assert [r.path for r in model.requests] == [
        ("agent:0.0", "llm:0"),
        ("agent:0.0", "llm:1"),
    ]
    assert text(model.requests[0].messages[1]) == "go"
