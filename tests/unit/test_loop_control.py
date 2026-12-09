"""Ticket #32: ToolLoopBrain's override points (ADR 0017)."""

from agents.toolloop import FINAL_ANSWER, Msg, Planned, ToolLoopBrain, delegate_spec
from kernel.brain import Pins
from kernel.effects import (
    AgentResult,
    CallLLM,
    CallTool,
    Done,
    EffectResult,
    ToolCall,
)
from kernel.events import Shown
from tests.support import response, spec


def model_turn(brain, state, text="", calls=()):
    """Fold one model call into `state`; returns the next state and decision."""
    [llm] = brain.decide(state)
    assert isinstance(llm, CallLLM)
    result = EffectResult(
        effect_id=llm.effect_id, value=response(text, calls).model_dump(mode="json")
    )
    state = brain.fold(state, [llm], [result])
    return state, brain.decide(state)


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
    assert sent[1].content == "find it"
    assert sent[2].tool_calls[0].id == "c1"
    assert sent[3].content == "second"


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
    tools = [m for m in view(llm) if m.role == "tool"]
    assert [(m.tool_call_id, m.content) for m in tools] == [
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
    assert view(llm)[-1].content == "12:00"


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
    assert [m.content for m in view(llm) if m.role == "tool"] == [
        "abcde [truncated]",
        "helpe [truncated]",
        "tiny",
    ]


class InsistOnFinalAnswer(ToolLoopBrain):
    """A text-only reply doesn't end the run: the model is asked to call final_answer."""

    def on_text_reply(self, state, reply):
        nudge = Msg(role="user", content=f"Call {FINAL_ANSWER} to finish.")
        return state.model_copy(update={"messages": [*state.messages, nudge]})


def test_on_text_reply_override_keeps_the_run_going():
    b = InsistOnFinalAnswer("a", "p", [spec("echo")])
    state, decision = model_turn(b, b.start("t", Pins()), text="I think 42")
    [llm] = decision
    assert llm.effect_id == "llm:1"
    sent = view(llm)
    assert [m.content for m in sent[-2:]] == ["I think 42", "Call final_answer to finish."]  # fmt: skip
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
    _, decision = model_turn(b, b.start("t", Pins()), text="done early")
    assert decision == [Done(answer="done early")]
