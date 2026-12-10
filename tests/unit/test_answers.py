"""Ticket #46: structured answers (A3), answer retries, text nudges, Done.error."""

import json
from typing import Literal

import pytest
from pydantic import BaseModel, ConfigDict, Field, RootModel

from agents.toolloop import (
    FINAL_ANSWER,
    FINAL_ANSWER_SPEC,
    ToolLoopBrain,
    delegate_spec,
)
from kernel.agent import build_registry, make_agent
from kernel.batch import BrainError
from kernel.brain import Pins
from kernel.effects import AgentResult, CallLLM, CallTool, Done, EffectResult
from tests.harness import host
from tests.support import ScriptBrain, ScriptedModel, model_turn, response, spec, text


class Verdict(BaseModel):
    cause: Literal["paid_search", "organic", "email"]
    drop_pct: float = Field(ge=0, le=100)


class Source(BaseModel):
    title: str  # a field named like the schema keyword
    url: str | None = None


class Report(BaseModel):
    summary: str = "none"
    sources: list[Source] = Field(default_factory=list)


class Node(BaseModel):
    name: str
    children: list[Node] = Field(default_factory=list)


VALID = {"cause": "paid_search", "drop_pct": 41.0}
BAD = {"cause": "weather", "drop_pct": 41.0}


def final(answer):
    return [("c9", FINAL_ANSWER, answer)]


def schema_of(brain):
    [answer] = [t for t in brain.model_tools if t.name == FINAL_ANSWER]
    return answer.input_schema


def tool_results(state):
    return [(text(r), r.is_error) for r in state.messages[-1].parts]


def ok(effects, value="ok"):
    return [EffectResult(effect_id=e.effect_id, value=value) for e in effects]


# The final_answer schema --------------------------------------------------------


def test_without_an_output_type_final_answer_is_unchanged():
    assert schema_of(ToolLoopBrain("a", "p", [])) == FINAL_ANSWER_SPEC.input_schema


def test_the_schema_is_closed_and_every_property_required():
    schema = schema_of(ToolLoopBrain("a", "p", [], output=Report))
    assert schema["type"] == "object"
    assert schema["required"] == ["summary", "sources"]
    assert schema["additionalProperties"] is False
    source = schema["$defs"]["Source"]
    assert source["required"] == ["title", "url"]
    assert source["additionalProperties"] is False
    assert set(source["properties"]) == {"title", "url"}  # a field, not a keyword
    dumped = json.dumps(schema)
    assert '"default"' not in dumped
    assert '"title": "' not in dumped  # pydantic's titles are dropped


def test_constraints_stay_in_the_schema():
    schema = schema_of(ToolLoopBrain("a", "p", [], output=Verdict))
    assert schema["properties"]["drop_pct"] == {
        "type": "number",
        "minimum": 0,
        "maximum": 100,
    }


def test_a_recursive_output_type_has_an_object_root():
    schema = schema_of(ToolLoopBrain("a", "p", [], output=Node))
    assert schema["type"] == "object"
    assert schema["properties"]["children"]["items"] == {"$ref": "#/$defs/Node"}
    assert schema["$defs"]["Node"]["additionalProperties"] is False


@pytest.mark.parametrize(
    "options",
    [
        {"output": dict},
        {"output": Verdict(cause="email", drop_pct=1)},
        {"output": RootModel[list[int]]},
        {"answer_retries": -1},
        {"answer_retries": True},
        {"answer_retries": 1.0},
        {"text_nudges": -1},
        {"text_nudges": None},
    ],
)
def test_bad_constructor_arguments_raise(options):
    with pytest.raises(ValueError):
        ToolLoopBrain("a", "p", [], **options)


# Typed answers in the brain ------------------------------------------------------


def test_a_valid_typed_answer_is_done_as_json():
    b = ToolLoopBrain("a", "p", [], output=Verdict)
    state, decision = model_turn(
        b, b.start("t", Pins()), calls=final({"cause": "email", "drop_pct": "12.5"})
    )
    assert decision == [Done(answer={"cause": "email", "drop_pct": 12.5})]
    assert state.answer == {"cause": "email", "drop_pct": 12.5}


def test_an_untyped_answer_shares_the_validation_path():
    b = ToolLoopBrain("a", "p", [])
    state, [llm] = model_turn(
        b, b.start("t", Pins()), calls=final({"answer": "x", "extra": 1})
    )
    assert isinstance(llm, CallLLM)
    [(reply, is_error)] = tool_results(state)
    assert is_error and reply.startswith("Error (invalid_args): Invalid final answer:")
    assert "extra: Extra inputs are not permitted" in reply
    assert state.invalid_answers == 1
    _, decision = model_turn(b, state, calls=final({"answer": "x"}))
    assert decision == [Done(answer="x")]


def test_the_validation_error_names_each_field_and_its_input():
    b = ToolLoopBrain("a", "p", [], output=Verdict)
    state, [llm] = model_turn(
        b, b.start("t", Pins()), calls=final({"cause": "weather"})
    )
    assert isinstance(llm, CallLLM)
    [(reply, _)] = tool_results(state)
    assert reply == (
        "Error (invalid_args): Invalid final answer:"
        " cause: Input should be 'paid_search', 'organic' or 'email' (got \"weather\");"
        " drop_pct: Field required."
        " Call final_answer again with an answer that matches its schema."
    )
    assert state.answer_error == (
        "cause: Input should be 'paid_search', 'organic' or 'email' (got \"weather\");"
        " drop_pct: Field required"
    )


def test_an_invalid_typed_answer_waits_for_its_siblings_and_is_counted_once():
    b = ToolLoopBrain("a", "p", [spec("echo")], output=Verdict)
    state, effects = model_turn(
        b,
        b.start("t", Pins()),
        calls=[("c0", "echo", {"value": "x"}), *final(BAD), *final(BAD)],
    )
    assert [type(e) for e in effects] == [CallTool]  # the siblings still run
    assert state.invalid_answers == 0  # counted when the turn settles
    state = b.fold(state, effects, ok(effects, "echoed"))
    [echo, first, second] = tool_results(state)
    assert echo == ("echoed", False)
    assert first[1] and "cause" in first[0]
    assert second[1] and "cause" in second[0]
    assert state.invalid_answers == 1  # one model reply, one try
    assert state.answer is None
    assert isinstance(b.decide(state)[0], CallLLM)


def test_a_valid_typed_answer_waits_for_its_siblings():
    b = ToolLoopBrain("a", "p", [spec("echo")], output=Verdict)
    state, effects = model_turn(
        b, b.start("t", Pins()), calls=[("c0", "echo", {}), *final(VALID)]
    )
    state = b.fold(state, effects, ok(effects))
    assert b.decide(state) == [Done(answer=VALID)]
    failed = [EffectResult(effect_id="tool:0.0", error_kind="permanent", error="no")]
    state, effects = model_turn(
        b, b.start("t", Pins()), calls=[("c0", "echo", {}), *final(VALID)]
    )
    state = b.fold(state, effects, failed)
    assert state.answer is None and state.invalid_answers == 0  # discarded, valid
    assert isinstance(b.decide(state)[0], CallLLM)


def test_spent_answer_retries_after_siblings_end_the_run_failed():
    b = ToolLoopBrain("a", "p", [spec("echo")], output=Verdict, answer_retries=0)
    state, effects = model_turn(
        b, b.start("t", Pins()), calls=[("c0", "echo", {}), *final(BAD)]
    )
    state = b.fold(state, effects, ok(effects))
    [done] = b.decide(state)
    assert done == Done(
        answer=None,
        error="answer_retries (0) spent: the last final answer was invalid:"
        " cause: Input should be 'paid_search', 'organic' or 'email' (got \"weather\")",
    )


def test_show_gives_a_typed_answer_as_json_and_an_invalid_one_not_at_all():
    b = ToolLoopBrain("a", "p", [], output=Verdict)
    good = response("Done.", final(VALID)).message
    bad = response("Done.", final(BAD)).message
    assert b.show("llm:0", good).text == "Done.\n\n" + json.dumps(VALID)
    assert b.show("llm:0", bad).text == "Done."


# Text replies -------------------------------------------------------------------


def test_a_text_reply_is_nudged_without_an_output_type():
    b = ToolLoopBrain("a", "p", [])
    state, [llm] = model_turn(b, b.start("t", Pins()), text="It's 42.")
    assert llm.effect_id == "llm:1"
    assert state.text_replies == 1 and state.answer is None
    assert text(state.messages[-1]) == (
        "Your reply did not end your run. To finish, call final_answer."
    )
    _, decision = model_turn(b, state, text="Still 42.")
    assert decision == [
        Done(
            answer=None,
            error="text_nudges (1) spent: the model replied with text"
            " instead of calling final_answer",
        )
    ]


def test_the_text_limit_error_also_names_the_last_validation_error():
    b = ToolLoopBrain("a", "p", [], output=Verdict, text_nudges=0)
    state, _ = model_turn(b, b.start("t", Pins()), calls=final(BAD))
    _, [done] = model_turn(b, state, text="Sorry.")
    assert done.error is not None
    assert done.error.startswith("text_nudges (0) spent:")
    assert done.error.endswith(
        "; the last final answer was invalid: " + state.answer_error
    )


def test_counters_are_totals_per_run():
    b = ToolLoopBrain("a", "p", [spec("echo")], text_nudges=1)
    state, _ = model_turn(b, b.start("t", Pins()), text="one")
    state, effects = model_turn(b, state, calls=[("c0", "echo", {})])
    state = b.fold(state, effects, ok(effects))  # a good turn doesn't reset it
    _, [done] = model_turn(b, state, text="two")
    assert isinstance(done, Done) and done.error is not None


def test_replay_gives_the_same_state():
    b = ToolLoopBrain("a", "p", [spec("echo")], output=Verdict)
    turns = [
        dict(text="hm"),
        dict(calls=[("c0", "echo", {}), *final(BAD)]),
        dict(calls=final(VALID)),
    ]

    def play():
        state = b.start("t", Pins())
        for turn in turns:
            state, effects = model_turn(b, state, **turn)
            if effects and isinstance(effects[0], CallTool):
                state = b.fold(state, effects, ok(effects))
        return state

    assert play() == play()
    assert play().answer == VALID


# The kernel: Done.error ends the run failed (K2) -------------------------------


@pytest.mark.parametrize("runtime", ["plain", "langgraph"])
async def test_done_with_error_ends_the_run_failed_on_both_hosts(tmp_path, runtime):
    brain = ScriptBrain([[Done(answer="partial", error="gave up")]])
    status = await host(tmp_path, [brain], runtime=runtime).start("t", "test", "go")
    assert status.result == AgentResult(
        status="failed", answer="partial", steps=0, error="gave up"
    )


@pytest.mark.parametrize("runtime", ["plain", "langgraph"])
async def test_done_with_error_still_needs_a_json_answer(tmp_path, runtime):
    brain = ScriptBrain([[Done(answer=float("nan"), error="gave up")]])
    with pytest.raises(BrainError, match="Done answer must be JSON"):
        await host(tmp_path, [brain], runtime=runtime).start("t", "test", "go")


@pytest.mark.parametrize("runtime", ["plain", "langgraph"])
async def test_a_typed_sub_agent_that_gives_up_fails_to_its_parent(tmp_path, runtime):
    lead = ToolLoopBrain(
        "lead", "Delegate.", [delegate_spec("ask_typed", "Ask")],
        delegates={"ask_typed": "typed"},
    )  # fmt: skip
    typed = ToolLoopBrain("typed", "Answer.", [], output=Verdict, answer_retries=0)
    model = ScriptedModel(
        {
            ("llm:0",): response(calls=[("c0", "ask_typed", {"task": "why?"})]),
            ("agent:0.0", "llm:0"): response(calls=final(BAD)),
            ("llm:1",): response(calls=final({"answer": "unknown"})),
        }
    )
    build_registry([make_agent(lead), make_agent(typed)])
    status = await host(tmp_path, [lead, typed], runtime=runtime, model=model).start(
        "t", "lead", "go"
    )
    assert (status.result.status, status.result.answer) == ("done", "unknown")
    tool_message = model.requests[-1].messages[-1]
    seen = text(tool_message)
    assert tool_message["parts"][0]["is_error"]
    assert seen.startswith(
        "Error (permanent): sub-agent failed: answer_retries (0) spent:"
        " the last final answer was invalid: cause:"
    )
    assert '"status": "failed"' in seen and '"answer": null' in seen


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")
    n: int


def test_the_output_types_own_config_applies():
    b = ToolLoopBrain("a", "p", [], output=Strict)
    state, _ = model_turn(b, b.start("t", Pins()), calls=final({"n": 1, "m": 2}))
    assert "m: Extra inputs are not permitted" in tool_results(state)[0][0]
