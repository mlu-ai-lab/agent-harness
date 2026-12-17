"""U57 and U58 (building blocks, #132): questions in the one pause, and their A2UI
cards (F9, ADR 0076).

`ask_user: true` in an agent file gives its model the `ask_user` tool, which the
tool-loop brain answers itself. Its arguments (ADR 0077): `question`, and for a
decision question `options` (each `id`, `label`, `gets`, `gives_up`, optional
`recommended` and `current`), `qualities` and `scores` (option id -> quality ->
level). A `Choice` reaches the model as the `ask_user` result.
"""

import asyncio
import json
import sqlite3

import pytest

from agents.harness import Harness
from agents.tools import tool
from features.ask import render_text, validate_question
from kernel.effects import ApprovalRequest, Choice, Option, Question
from kernel.ids import RunScope
from kernel.ports import Finished, Paused
from tests.blocks import blocks_harness, requests_at
from tests.support import ScriptedModel, final, response, stub_xfail, text

LEAD = """---
description: Plans a launch
tools: [publish]
delegates: [helper]
ask_user: {ttl}
---
You plan the launch and ask when a choice is the user's.
"""
HELPER = """---
description: Names things
ask_user: true
---
You name things.
"""
STORAGE = {
    "question": "Where should the run files live?",
    "options": [
        {
            "id": "sqlite",
            "label": "SQLite",
            "gets": "no setup",
            "gives_up": "one machine",
        },
        {
            "id": "postgres",
            "label": "Postgres",
            "gets": "every worker sees them",
            "gives_up": "a database to run",
            "recommended": True,
            "current": True,
        },
    ],
    "qualities": ["reach", "cost"],
    "scores": {
        "sqlite": {"reach": "low", "cost": "high"},
        "postgres": {"reach": "high", "cost": "medium"},
    },
}
NAME = {"question": "What should the report be called?"}


@tool(risk="write", approval=True)
def publish(text: str) -> str:
    """Publish a text."""
    return "published"


def files(ttl="true"):
    return {"lead": LEAD.format(ttl=ttl), "helper": HELPER}


def ask(call_id, args):
    return (call_id, "ask_user", args)


def pause_script():
    return {
        ("llm:0",): response(
            calls=[
                ask("call_0", STORAGE),
                ("call_1", "publish", {"text": "plan"}),
                ("call_2", "ask_helper", {"task": "Name the report."}),
            ]
        ),
        ("agent:0.2", "llm:0"): response(calls=[ask("call_0", NAME)]),
        ("agent:0.2", "llm:1"): final("Q3 report"),
        ("llm:1",): final("planned"),
    }


def build(tmp_path, model, ttl="true"):
    return blocks_harness(tmp_path, files(ttl), model, tools=[publish])


def split(paused):
    questions = [r for r in paused.requests if isinstance(r, Question)]
    approvals = [r for r in paused.requests if isinstance(r, ApprovalRequest)]
    return questions, approvals


def answers_for(paused):
    questions, [approval] = split(paused)
    by_text = {q.text: q for q in questions}
    return {
        by_text[STORAGE["question"]].question_id: Choice(
            option_id="postgres", note="keep it simple", answerer="Mi"
        ),
        by_text[NAME["question"]].question_id: Choice(text="Q3 report", answerer="Mi"),
        approval.approval_id: Harness.approve(approval, "Mi"),
    }


@stub_xfail("#132")
async def test_U57_questions_and_approvals_share_one_pause_answered_by_id(tmp_path):
    model = ScriptedModel(pause_script())
    h = build(tmp_path, model)
    paused = await h.run("lead", "Plan the launch.", thread="t1")
    assert isinstance(paused, Paused)
    questions, approvals = split(paused)
    assert len(paused.requests) == 3 and len(approvals) == 1
    by_text = {q.text: q for q in questions}
    decision, free = by_text[STORAGE["question"]], by_text[NAME["question"]]
    assert [o.id for o in decision.options] == ["sqlite", "postgres"]
    assert decision.recommended == "postgres" and decision.qualities == [
        "reach",
        "cost",
    ]
    assert free.options == []  # a free-text question
    assert free.scope.path[0] == "agent:0.2"  # the sub-agent's question, with its path
    assert decision.expires_at is not None  # stamped by the host
    done = await h.resume(paused, answers_for(paused))  # every answer in one call
    assert isinstance(done, Finished) and done.result.answer == "planned"
    lead_view = text(requests_at(model, ("llm:1",))[0].messages[-1])
    assert "postgres" in lead_view and "keep it simple" in lead_view
    helper_view = text(requests_at(model, ("agent:0.2", "llm:1"))[0].messages[-1])
    assert "Q3 report" in helper_view
    with sqlite3.connect(h.database) as db:  # saved in the approval store
        saved = db.execute(
            "SELECT count(*) FROM approvals WHERE thread_id = 't1'"
        ).fetchone()
    assert saved[0] == 3
    report = await h.replay(done.run_id)  # the recorded answers, with no pause
    assert report.first_divergence is None and report.live_calls == 0
    assert report.result.answer == "planned"


@stub_xfail("#132")
@pytest.mark.parametrize(
    ("broken", "rule"),
    [
        ({**STORAGE, "options": STORAGE["options"][:1]}, "options"),
        (
            {
                **STORAGE,
                "options": [{**o, "recommended": True} for o in STORAGE["options"]],
            },
            "recommended",
        ),
        ({**STORAGE, "scores": {"sqlite": {"speed": "high"}}}, "quality"),
    ],
    ids=["one_option", "two_recommended", "unnamed_quality"],
)
async def test_U57_a_malformed_question_is_invalid_args_naming_the_rule(
    tmp_path, broken, rule
):
    model = ScriptedModel(
        {
            ("llm:0",): response(calls=[ask("call_0", broken)]),
            ("llm:1",): final("fixed"),
        }
    )
    done = await build(tmp_path, model).run("lead", "Plan.", thread="t1")
    assert isinstance(done, Finished)  # no pause for a malformed question
    refused = text(requests_at(model, ("llm:1",))[0].messages[-1])
    assert refused.startswith("Error (invalid_args)") and rule in refused


@stub_xfail("#132")
async def test_U57_an_answer_after_expiry_is_stale_and_asked_again(tmp_path):
    model = ScriptedModel(
        {("llm:0",): response(calls=[ask("call_0", NAME)]), ("llm:1",): final("named")}
    )
    h = build(tmp_path, model, ttl="{ttl_s: 1}")
    paused = await h.run("lead", "Name it.", thread="t1")
    [question] = paused.requests
    await asyncio.sleep(1.5)
    again = await h.resume(
        paused, {question.question_id: Choice(text="late", answerer="Mi")}
    )
    assert isinstance(again, Paused)
    [asked] = again.requests
    assert isinstance(asked, Question) and asked.text == NAME["question"]
    assert asked.expires_at > question.expires_at
    done = await h.resume(again, {asked.question_id: Choice(text="Q3", answerer="Mi")})
    assert isinstance(done, Finished)
    assert "Q3" in text(requests_at(model, ("llm:1",))[0].messages[-1])


SCOPE = RunScope(thread_id="t1", run_id="r1", path=("tool:0.0", "ask:0"))
DECISION = Question(
    question_id="q1",
    scope=SCOPE,
    text=STORAGE["question"],
    options=[
        Option(id="sqlite", label="SQLite", gets="no setup", gives_up="one machine"),
        Option(
            id="postgres",
            label="Postgres",
            gets="every worker sees them",
            gives_up="a database to run",
            current=True,
        ),
    ],
    recommended="postgres",
    qualities=["reach", "cost"],
    scores=STORAGE["scores"],
)


@stub_xfail("#132")
def test_U57_validate_question_names_each_broken_rule():
    assert validate_question(DECISION) == []
    assert (
        validate_question(
            DECISION.model_copy(update={"options": [], "recommended": None})
        )
        == []
    )
    one = DECISION.model_copy(
        update={"options": DECISION.options[:1], "recommended": "sqlite"}
    )
    assert any("options" in p for p in validate_question(one))
    unknown = DECISION.model_copy(update={"recommended": "s3"})
    assert any("recommended" in p for p in validate_question(unknown))
    none = DECISION.model_copy(update={"recommended": None})
    assert any("recommended" in p for p in validate_question(none))
    six = DECISION.model_copy(update={"qualities": list("abcdef")})
    assert any("qualities" in p for p in validate_question(six))
    stray = DECISION.model_copy(update={"scores": {"sqlite": {"speed": "high"}}})
    assert any("quality" in p for p in validate_question(stray))


@stub_xfail("#132")
async def test_U58_each_request_in_a_pause_is_written_once_as_a2ui(tmp_path):
    from ports.a2ui import to_a2ui

    model = ScriptedModel(pause_script())
    h = build(tmp_path, model)
    paused = await h.run("lead", "Plan the launch.", thread="t1")
    assert isinstance(paused, Paused)
    done = await build(tmp_path, ScriptedModel(pause_script())).resume(
        paused, answers_for(paused)
    )
    assert isinstance(done, Finished)
    cards = [
        e
        for e in h.outbox.read()
        if e.get("type") == "CUSTOM" and e.get("name") == "a2ui"
    ]
    expected = [to_a2ui(request) for request in paused.requests]
    assert sorted(json.dumps(c["value"], sort_keys=True) for c in cards) == sorted(
        json.dumps(e, sort_keys=True) for e in expected
    )  # one card per request, never repeated by the resume
    decision = json.dumps(
        to_a2ui(
            next(r for r in paused.requests if isinstance(r, Question) and r.options)
        )
    )
    for word in ("SQLite", "Postgres", "postgres", "reach", "cost", "high", "medium"):
        assert word in decision


@stub_xfail("#132")
def test_U58_the_text_renderer_shows_options_marks_and_scores_in_order():
    shown = render_text(DECISION)
    lines = shown.splitlines()
    assert DECISION.text in shown
    for option in DECISION.options:
        assert (
            option.label in shown and option.gets in shown and option.gives_up in shown
        )
    postgres = next(line for line in lines if "Postgres" in line)
    sqlite = next(line for line in lines if "SQLite" in line)
    assert "recommended" in postgres.lower() and "recommended" not in sqlite.lower()
    assert "current" in postgres.lower() and "current" not in sqlite.lower()
    header = next(line for line in lines if "reach" in line and "cost" in line)
    assert header.index("reach") < header.index("cost")  # quality order
    table = lines[lines.index(header) + 1 :]
    row = next(line for line in table if "sqlite" in line.lower())
    assert row.lower().index("low") < row.lower().index("high")  # reach, then cost
    approval = ApprovalRequest(
        approval_id="a1",
        scope=SCOPE,
        target_call_id="call_1",
        tool="publish",
        args={"text": "plan"},
        args_hash="h",
    )
    assert "publish" in render_text(approval) and "plan" in render_text(approval)
