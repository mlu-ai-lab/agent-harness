"""ToolLoopBrain as a pure brain (A1) and prompt files (A2), driven without a host."""

import pytest

from agents.prompts import load_prompts
from agents.toolloop import FINAL_ANSWER, Msg, ToolLoopBrain, delegate_spec
from kernel.brain import Pins, SkillPin
from kernel.effects import (
    AgentResult,
    CallLLM,
    CallTool,
    Done,
    EffectResult,
    RunAgent,
)
from kernel.events import Shown
from tests.support import response, spec


def brain(**options):
    return ToolLoopBrain(
        "lead",
        "Be brief.",
        [spec("echo"), delegate_spec("ask_helper", "Ask the helper")],
        delegates={"ask_helper": "helper"},
        **options,
    )


def model_turn(b, state, text="", calls=()):
    """Fold one model call into `state`; returns the next state and decision."""
    [llm] = b.decide(state)
    assert isinstance(llm, CallLLM)
    result = EffectResult(
        effect_id=llm.effect_id, value=response(text, calls).model_dump(mode="json")
    )
    state = b.fold(state, [llm], [result])
    return state, b.decide(state)


def ok(effect, value="ok"):
    if isinstance(effect, RunAgent):
        value = AgentResult(status="done", answer=value, steps=1).model_dump(
            mode="json"
        )
    return EffectResult(effect_id=effect.effect_id, value=value)


def failed(effect, kind="permanent"):
    return EffectResult(effect_id=effect.effect_id, error_kind=kind, error="boom")


def tool_messages(llm):
    return [Msg.model_validate(m) for m in llm.messages if m["role"] == "tool"]


def test_first_decision_is_one_model_call_with_system_task_and_tools():
    b = brain()
    [llm] = b.decide(b.start("find it", Pins()))
    assert llm.effect_id == "llm:0"
    assert [Msg.model_validate(m).role for m in llm.messages] == ["system", "user"]
    assert llm.messages[0]["content"] == "Be brief."
    assert llm.messages[1]["content"] == "find it"
    assert [t.name for t in llm.tools] == ["echo", "ask_helper", FINAL_ANSWER]
    final = llm.tools[-1]
    assert final.input_schema["required"] == ["answer"]
    assert FINAL_ANSWER not in [t.name for t in b.tools]


def test_skills_add_read_skill_and_put_the_pinned_catalogue_in_the_view():
    pin = SkillPin(
        name="funnel", description="Decompose metrics", version="v", trusted=True,
        files={"SKILL.md": "---\nname: funnel\n---\nsecret body"},
    )  # fmt: skip
    b = ToolLoopBrain("a", "Analyse.", [spec()], skills=["funnel"])
    assert [t.name for t in b.tools] == ["echo", "read_skill"]
    [llm] = b.decide(b.start("t", Pins(skills={"funnel": pin})))
    system = Msg.model_validate(llm.messages[0]).content
    assert system.startswith("Analyse.")
    assert "funnel: Decompose metrics" in system
    assert "secret body" not in str(llm.messages)
    assert "read_skill" in [t.name for t in llm.tools]


def test_a_turn_becomes_one_batch_delegates_run_agents_others_call_tools():
    b = brain()
    state, effects = model_turn(
        b,
        b.start("t", Pins()),
        calls=[
            ("c0", "ask_helper", {"task": "dig"}),
            ("c1", "echo", {"value": "x"}),
            ("c2", "not_given", {}),
        ],
    )
    assert effects == [
        RunAgent(effect_id="agent:0.0", agent="helper", task="dig"),
        CallTool.model_validate(
            {"effect_id": "tool:0.1", "call": {"id": "c1", "name": "echo", "args": {"value": "x"}}}
        ),
        CallTool.model_validate(
            {"effect_id": "tool:0.2", "call": {"id": "c2", "name": "not_given", "args": {}}}
        ),
    ]  # fmt: skip
    results = [ok(effects[0], "found"), ok(effects[1], {"n": 1}), failed(effects[2])]
    state = b.fold(state, effects, results)
    [llm] = b.decide(state)
    assert llm.effect_id == "llm:1"
    messages = tool_messages(llm)
    assert [m.tool_call_id for m in messages] == ["c0", "c1", "c2"]
    assert messages[0].content == "found"
    assert messages[1].content == '{"n": 1}'
    assert "permanent" in messages[2].content and "boom" in messages[2].content


def test_text_only_reply_ends_the_run():
    b = brain()
    _, decision = model_turn(b, b.start("t", Pins()), text="all done")
    assert decision == [Done(answer="all done")]


def test_final_answer_alone_ends_the_run_without_another_model_call():
    b = brain()
    _, decision = model_turn(
        b, b.start("t", Pins()), calls=[("c0", FINAL_ANSWER, {"answer": "42"})]
    )
    assert decision == [Done(answer="42")]


def test_final_answer_waits_for_ok_siblings_then_is_done():
    b = brain()
    state, effects = model_turn(
        b,
        b.start("t", Pins()),
        calls=[("c0", FINAL_ANSWER, {"answer": "42"}), ("c1", "echo", {})],
    )
    assert [e.effect_id for e in effects] == ["tool:0.1"]
    state = b.fold(state, effects, [ok(effects[0])])
    assert b.decide(state) == [Done(answer="42")]


@pytest.mark.parametrize("kind", ["invalid_args", "permanent", "unknown_outcome"])
def test_a_failed_sibling_discards_the_final_answer(kind):
    b = brain()
    state, effects = model_turn(
        b,
        b.start("t", Pins()),
        calls=[("c0", FINAL_ANSWER, {"answer": "42"}), ("c1", "echo", {})],
    )
    state = b.fold(state, effects, [failed(effects[0], kind)])
    [llm] = b.decide(state)
    assert llm.effect_id == "llm:1"
    messages = tool_messages(llm)
    assert [m.tool_call_id for m in messages] == ["c0", "c1"]
    assert "discarded" in messages[0].content


def test_invalid_final_answer_is_sent_back_and_the_model_asked_again():
    b = brain()
    _, decision = model_turn(
        b, b.start("t", Pins()), calls=[("c0", FINAL_ANSWER, {"answer": 42})]
    )
    [llm] = decision
    assert llm.effect_id == "llm:1"
    [message] = tool_messages(llm)
    assert message.tool_call_id == "c0" and "invalid_args" in message.content


def test_malformed_delegate_call_is_answered_by_the_brain_and_fails_siblings():
    b = brain()
    state, effects = model_turn(
        b,
        b.start("t", Pins()),
        calls=[
            ("c0", "ask_helper", {"job": "dig"}),
            ("c1", "echo", {}),
            ("c2", FINAL_ANSWER, {"answer": "early"}),
        ],
    )
    assert [e.effect_id for e in effects] == ["tool:0.1"]
    state = b.fold(state, effects, [ok(effects[0])])
    [llm] = b.decide(state)
    messages = tool_messages(llm)
    assert [m.tool_call_id for m in messages] == ["c0", "c1", "c2"]
    assert "invalid_args" in messages[0].content
    assert "discarded" in messages[2].content


def test_failed_subagent_reaches_the_model_with_its_partial_answer():
    b = brain()
    state, effects = model_turn(
        b, b.start("t", Pins()), calls=[("c0", "ask_helper", {"task": "dig"})]
    )
    partial = AgentResult(status="stopped", answer="half", steps=3, error="max")
    result = EffectResult(
        effect_id="agent:0.0",
        value=partial.model_dump(mode="json"),
        error_kind="permanent",
        error="sub-agent stopped",
    )
    state = b.fold(state, effects, [result])
    [message] = tool_messages(b.decide(state)[0])
    assert "sub-agent stopped" in message.content and "half" in message.content


def test_show_names_each_call_by_the_effect_it_becomes():
    b = brain()
    message = response(
        "thinking",
        [
            ("c0", "ask_helper", {"task": "dig"}),
            ("c1", "echo", {}),
            ("c2", FINAL_ANSWER, {"answer": "42"}),
            ("c3", "ask_helper", {}),
        ],
    ).message
    shown = Shown.model_validate(b.show("llm:3", message))
    assert [(c.effect_id, c.call.id) for c in shown.calls] == [
        ("agent:3.0", "c0"),
        ("tool:3.1", "c1"),
    ]
    assert "thinking" in shown.text and "42" in shown.text


def test_state_round_trips_through_json():
    b = brain()
    state, _ = model_turn(
        b,
        b.start("t", Pins()),
        calls=[("c0", FINAL_ANSWER, {"answer": "42"}), ("c1", "echo", {})],
    )
    again = b.State.model_validate_json(state.model_dump_json())
    assert b.decide(again) == b.decide(state)


def test_misconfigured_brains_fail_at_construction():
    with pytest.raises(ValueError, match="no tool spec"):
        ToolLoopBrain("a", "p", [], delegates={"ask": "helper"})
    with pytest.raises(ValueError, match=FINAL_ANSWER):
        ToolLoopBrain("a", "p", [spec(FINAL_ANSWER)])


def test_delegate_spec_takes_one_task_string():
    tool = delegate_spec("ask_helper", "Ask")
    assert tool.name == "ask_helper" and tool.description == "Ask"
    assert tool.input_schema["required"] == ["task"]
    assert tool.risk == "read" and not tool.requires_approval


def test_prompt_file_overrides_a_tool_description(tmp_path):
    (tmp_path / "system.md").write_text("system\n")
    (tmp_path / "tools").mkdir()
    (tmp_path / "tools" / "echo.md").write_text("Echo the value back.\n")
    prompts = load_prompts(tmp_path)
    echo, other = prompts.describe([spec("echo"), spec("other")])
    assert echo.description == "Echo the value back."
    assert other.description == "other"


def test_prompt_files_keep_raw_text_and_reject_non_utf8(tmp_path):
    (tmp_path / "crlf.md").write_bytes(b"a\r\nb")
    assert load_prompts(tmp_path).files == {"crlf.md": "a\r\nb"}
    (tmp_path / "bad.md").write_bytes(b"\xff")
    with pytest.raises(ValueError, match=r"bad\.md"):
        load_prompts(tmp_path)


def test_settings_go_with_every_model_call_and_default_to_none():
    b = brain(settings={"model": "small"}, description="Leads")
    assert b.description == "Leads"
    [llm] = b.decide(b.start("go", Pins()))
    assert isinstance(llm, CallLLM) and llm.settings == {"model": "small"}
    [plain] = brain().decide(brain().start("go", Pins()))
    assert isinstance(plain, CallLLM) and plain.settings == {}
