"""U35 (M1a): structured answers (A3, ADR 0024).

With an output type, `final_answer` carries its JSON schema and a valid answer
reaches `Done.answer` as JSON; an invalid answer gets the validation error back
and up to `answer_retries` retries; a text-only reply gets up to `text_nudges`
nudges; a spent limit ends the run `failed`, naming the limit and the last
validation error. Both limits are set per agent, in Python and in markdown.
"""

import json
from typing import Literal

import pytest
from pydantic import BaseModel, Field

from agents.harness import Harness
from agents.toolloop import ToolLoopBrain
from tests.harness import host
from tests.support import ScriptedModel, response

pytestmark = pytest.mark.xfail(strict=True, raises=NotImplementedError, reason="#46")

TASK = "Why did signups drop?"


class Verdict(BaseModel):
    cause: Literal["paid_search", "organic", "email"]
    drop_pct: float = Field(ge=0, le=100)


VALID = {"cause": "paid_search", "drop_pct": 41.0}
BAD_CAUSE = {"cause": "weather", "drop_pct": 41.0}
BAD_DROP = {"cause": "paid_search", "drop_pct": 410.0}


def final(answer, call_id="call_0"):
    return response(calls=[(call_id, "final_answer", answer)])


def script(*replies):
    return {(f"llm:{i}",): reply for i, reply in enumerate(replies)}


async def run(tmp_path, brain, replies):
    model = ScriptedModel(script(*replies))
    status = await host(tmp_path, [brain], model=model).start("t", brain.name, TASK)
    return status.result, model


def added(model, i):
    """What model call i was sent beyond call i - 1, as JSON text."""
    before = len(model.requests[i - 1].messages)
    return json.dumps(model.requests[i].messages[before:])


def final_answer_schema(request):
    [spec] = [t for t in request.tools if t.name == "final_answer"]
    return spec.input_schema


async def test_U35_a_valid_answer_reaches_done_as_json(tmp_path):
    brain = ToolLoopBrain("typed", "Explain the drop.", [], output=Verdict)
    result, model = await run(tmp_path / "typed", brain, [final(VALID)])
    assert (result.status, result.answer, result.error) == ("done", VALID, None)
    schema = final_answer_schema(model.requests[0])
    assert set(schema["properties"]) == {"cause", "drop_pct"}
    assert sorted(schema["required"]) == ["cause", "drop_pct"]

    # No output type: the answer is a string, as in M0.
    plain = ToolLoopBrain("plain", "Explain the drop.", [])
    result, model = await run(
        tmp_path / "plain", plain, [final({"answer": "paid search"})]
    )
    assert (result.status, result.answer) == ("done", "paid search")
    assert final_answer_schema(model.requests[0])["properties"] == {
        "answer": {"type": "string"}
    }


async def test_U35_an_invalid_answer_gets_its_validation_error_back(tmp_path):
    brain = ToolLoopBrain("typed", "Explain the drop.", [], output=Verdict)
    result, model = await run(
        tmp_path, brain, [final(BAD_CAUSE), final(BAD_DROP), final(VALID)]
    )
    assert (result.status, result.answer) == ("done", VALID)
    assert len(model.requests) == 3  # the default answer_retries is 2
    assert "cause" in added(model, 1)
    assert "drop_pct" in added(model, 2)


@pytest.mark.parametrize("retries", [0, 1, None])
async def test_U35_spent_answer_retries_end_the_run_failed(tmp_path, retries):
    options = {} if retries is None else {"answer_retries": retries}
    allowed = 2 if retries is None else retries
    brain = ToolLoopBrain("typed", "Explain the drop.", [], output=Verdict, **options)
    replies = [final(BAD_CAUSE)] * allowed + [final(BAD_DROP)]
    result, model = await run(tmp_path, brain, replies)
    assert result.status == "failed"
    assert len(model.requests) == allowed + 1
    assert result.error is not None
    assert "answer_retries" in result.error
    assert "drop_pct" in result.error  # the last validation error


async def test_U35_a_text_reply_gets_a_nudge(tmp_path):
    brain = ToolLoopBrain("typed", "Explain the drop.", [], output=Verdict)
    result, model = await run(
        tmp_path, brain, [response("It was paid search."), final(VALID)]
    )
    assert (result.status, result.answer) == ("done", VALID)
    assert "final_answer" in added(model, 1)


@pytest.mark.parametrize("nudges", [0, 2, None])
async def test_U35_spent_text_nudges_end_the_run_failed(tmp_path, nudges):
    options = {} if nudges is None else {"text_nudges": nudges}
    allowed = 1 if nudges is None else nudges
    brain = ToolLoopBrain("typed", "Explain the drop.", [], output=Verdict, **options)
    replies = [response(f"Text reply {i}.") for i in range(allowed + 1)]
    result, model = await run(tmp_path, brain, replies)
    assert result.status == "failed"
    assert len(model.requests) == allowed + 1
    assert result.error is not None and "text_nudges" in result.error


async def test_U35_markdown_sets_the_output_type_and_both_limits(tmp_path):
    agents = tmp_path / "agents"
    agents.mkdir()
    (agents / "typed.md").write_text(
        "---\n"
        "description: Explains a metric drop\n"
        f"output: {__name__}:Verdict\n"
        "answer_retries: 0\n"
        "text_nudges: 0\n"
        "---\n"
        "Explain the drop.\n"
    )
    model = ScriptedModel(script(final(BAD_DROP)))
    harness = Harness.from_dir(agents, model=model, home=tmp_path / ".harness")
    result = (await harness.run("typed", TASK)).result
    assert result.status == "failed"
    assert result.error is not None and "answer_retries" in result.error
    assert set(final_answer_schema(model.requests[0])["properties"]) == {
        "cause",
        "drop_pct",
    }

    model = ScriptedModel(script(response("It was paid search.")))
    harness = Harness.from_dir(agents, model=model, home=tmp_path / ".harness2")
    result = (await harness.run("typed", TASK)).result
    assert result.status == "failed"
    assert result.error is not None and "text_nudges" in result.error

    model = ScriptedModel(script(final(VALID)))
    harness = Harness.from_dir(agents, model=model, home=tmp_path / ".harness3")
    assert (await harness.run("typed", TASK)).result.answer == VALID
