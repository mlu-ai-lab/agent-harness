"""U65 (M2a, #147): `just resume` answers a paused run from the shell (D3, C2, F9).

`agents.cli.resume(argv, model=...)` is the command, run in this process with a
scripted model, as U45's tests run `just run`: `just run --runtime langgraph`
pauses a run in ./.harness/, and `just resume <thread>` answers it through
`Host.resume`. The approver or answerer recorded is `shell:<OS user>`.
"""

import getpass
import json
from pathlib import Path

import pytest

from agents.cli import main, resume
from agents.harness import Harness
from agents.tools import tool
from runtimes.wiring import Backend
from tests.blocks import requests_at, seen
from tests.support import ScriptedModel, final, response, stub_xfail

HERE = __name__
SHELL = f"shell:{getpass.getuser()}"
LEAD = """---
description: Publishes reports
tools: [publish]
---
You publish reports.
"""
ASKER = """---
description: Picks a store
ask_user: true
---
You ask before choosing.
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
        },
    ],
}


@tool(risk="write", approval=True)
def publish(text: str) -> str:
    """Publish a report."""
    return f"published {text}"


def script(again=False):
    after = (
        response(calls=[("c1", "publish", {"text": "second"})])
        if again
        else final("done")
    )
    return {
        ("llm:0",): response(calls=[("c0", "publish", {"text": "first"})]),
        ("llm:1",): after,
        ("llm:2",): final("done twice"),
    }


@pytest.fixture
def folder(tmp_path, monkeypatch):
    (tmp_path / "agents").mkdir()
    (tmp_path / "agents" / "lead.md").write_text(LEAD)
    monkeypatch.chdir(tmp_path)
    return tmp_path


def paused(capsys, model, agent="lead"):
    """`just run --runtime langgraph --json` to a pause: (thread, run, requests).

    A question appears in `requests` with its `question_id` (ADR 0091)."""
    # `just run` reports a setup error as a failed run: load the agents first.
    Harness.from_dir(Path("agents"), model=model, tools=[publish], home=Path("check"))
    code = main(
        [agent, "Publish", "--json", "--runtime", "langgraph", "--tools", HERE],
        model=model,
    )
    out = json.loads(capsys.readouterr().out)
    assert (code, out["status"]) == (2, "paused"), out
    return out["thread_id"], out["run_id"], out["requests"]


def resumed(capsys, *argv, model):
    code = resume([*argv, "--json", "--tools", HERE], model=model)
    out, err = capsys.readouterr()
    return code, (json.loads(out) if out.strip() else None), err


def decisions(folder, run):
    return Backend(folder / ".harness" / "harness.sqlite").recordings.decisions(run)


@stub_xfail("#147")
def test_U65_approve_finishes_a_paused_run(folder, capsys):
    model = ScriptedModel(script())
    thread, run, [request] = paused(capsys, model)
    code, out, _ = resumed(
        capsys, thread, "--approve", request["approval_id"], model=model
    )
    assert (code, out["status"], out["answer"], out["run_id"]) == (
        0,
        "done",
        "done",
        run,
    )
    [decided] = decisions(folder, run)
    assert decided.decision is not None and decided.decision.approved
    assert decided.decision.approver == SHELL
    assert decided.decision.args_hash == request["args_hash"]


@stub_xfail("#147")
def test_U65_deny_with_a_reason_reaches_the_model(folder, capsys):
    model = ScriptedModel(script())
    thread, run, [request] = paused(capsys, model)
    code, out, _ = resumed(
        capsys,
        thread,
        "--deny",
        request["approval_id"],
        "--reason",
        "Not before the board meets",
        model=model,
    )
    assert (code, out["status"]) == (0, "done")
    [after] = requests_at(model, ("llm:1",))
    assert "Not before the board meets" in seen(after)
    [decided] = decisions(folder, run)
    assert not decided.decision.approved and decided.decision.approver == SHELL


@stub_xfail("#147")
@pytest.mark.parametrize("form", ["json", "file"])
def test_U65_answers_as_json(folder, capsys, form):
    model = ScriptedModel(script())
    thread, run, [request] = paused(capsys, model)
    answers = json.dumps({request["approval_id"]: {"approved": True}})
    if form == "json":
        given = ["--answers", answers]
    else:
        (folder / "answers.json").write_text(answers)
        given = ["--answers-file", str(folder / "answers.json")]
    code, out, _ = resumed(capsys, thread, *given, model=model)
    assert (code, out["status"]) == (0, "done")
    [decided] = decisions(folder, run)
    assert decided.decision.approved and decided.decision.approver == SHELL


@stub_xfail("#147")
def test_U65_answer_a_question_with_a_choice(folder, capsys):
    model = ScriptedModel(
        {
            ("llm:0",): response(calls=[("c0", "ask_user", STORAGE)]),
            ("llm:1",): final("postgres it is"),
        }
    )
    (folder / "agents" / "asker.md").write_text(ASKER)
    thread, _run, [question] = paused(capsys, model, agent="asker")
    question_id = question.get("question_id") or question.get("approval_id")
    code, out, _ = resumed(
        capsys, thread, "--answer", question_id, "postgres", model=model
    )
    assert (code, out["status"], out["answer"]) == (0, "done", "postgres it is")
    [after] = requests_at(model, ("llm:1",))
    assert "postgres" in seen(after)


@stub_xfail("#147")
def test_U65_usage_errors_exit_64_and_apply_nothing(folder, capsys):
    model = ScriptedModel(script())
    thread, run, [request] = paused(capsys, model)
    approval = request["approval_id"]
    wrong = [
        [thread, "--approve", "tool:9.9/ask:0"],  # not open in the pause
        [thread, "--deny", approval],  # a deny needs a reason
        [thread, "--answer", approval, "maybe"],  # an approval offers no choice
        [thread, "--approve", approval, "--runtime", "plain"],  # plain can't resume
        [thread, "--answers", "{not json"],
    ]
    for argv in wrong:
        code, out, err = resumed(capsys, *argv, model=model)
        assert code == 64, (argv, out, err)
        assert decisions(folder, run) == [], argv
        assert len(model.requests) == 1, argv
    code, out, _ = resumed(capsys, thread, "--approve", approval, model=model)
    assert (code, out["status"]) == (0, "done")


@stub_xfail("#147")
def test_U65_a_choice_the_question_doesnt_offer_exits_64(folder, capsys):
    model = ScriptedModel(
        {
            ("llm:0",): response(calls=[("c0", "ask_user", STORAGE)]),
            ("llm:1",): final("chosen"),
        }
    )
    (folder / "agents" / "asker.md").write_text(ASKER)
    thread, _, [question] = paused(capsys, model, agent="asker")
    question_id = question.get("question_id") or question.get("approval_id")
    code, _, _ = resumed(
        capsys, thread, "--answer", question_id, "mongodb", model=model
    )
    assert code == 64
    assert len(model.requests) == 1


@stub_xfail("#147")
def test_U65_a_run_that_pauses_again_exits_2(folder, capsys):
    model = ScriptedModel(script(again=True))
    thread, _run, [request] = paused(capsys, model)
    code, out, _ = resumed(
        capsys, thread, "--approve", request["approval_id"], model=model
    )
    assert (code, out["status"]) == (2, "paused")
    [second] = out["requests"]
    assert second["approval_id"] != request["approval_id"]
    assert second["args"] == {"text": "second"}
    code, out, _ = resumed(
        capsys, thread, "--approve", second["approval_id"], model=model
    )
    assert (code, out["answer"]) == (0, "done twice")
