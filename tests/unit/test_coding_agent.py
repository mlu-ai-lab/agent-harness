"""The coding reference agent (B1, #157): it fixes its toy project through its
workspace (F2, #161) and applies the fix once approved.

The run starts from a fresh copy of examples/coding/ with a scripted model, the
same script J1's journey drives (verify-agent-harness's journeys/coding.json),
and a fake sandbox, as the journey runs it.
"""

import json
import shutil
import subprocess
import sys

import pytest

from agents import cli
from agents.harness import Harness
from kernel.effects import Choice, Question
from kernel.ports import Finished, Paused
from tests.blocks import FakeSandboxBackend, reference_agent, reference_tools
from tests.support import ROOT, ScriptedModel, response

JOURNEY = ROOT / ".claude" / "skills" / "verify-agent-harness" / "scripts" / "journeys"


def suite_passes(project) -> bool:
    done = subprocess.run(
        [sys.executable, "-m", "unittest", "-q"],
        cwd=project,
        capture_output=True,
        check=False,
    )
    return done.returncode == 0


def journey_model():
    spec = json.loads((JOURNEY / "coding.json").read_text())
    (turn,) = spec["turns"]
    script = {
        tuple(path.split("/")): response(
            reply.get("text", ""), calls=[tuple(c) for c in reply.get("calls", [])]
        )
        for path, reply in turn["script"].items()
    }
    return turn, spec["answer"], ScriptedModel(script)


@pytest.fixture
def copy(tmp_path, monkeypatch):
    """A fresh copy of the agent's folder, as the folder `just run` runs in."""
    target = tmp_path / "coding"
    shutil.copytree(
        reference_agent("coding"),
        target,
        ignore=shutil.ignore_patterns("__pycache__", ".harness"),
    )
    monkeypatch.chdir(target)
    return target


def test_the_toy_project_starts_with_a_failing_test(copy):
    assert not suite_passes(copy / "project")


def test_the_shell_can_review_and_apply_the_coding_patch(
    copy, tmp_path, monkeypatch, capsys
):
    turn, answer, model = journey_model()
    monkeypatch.setattr(
        Harness,
        "_default_sandbox",
        lambda *_: FakeSandboxBackend(tmp_path / "sandboxes"),
    )
    tools = ["--tools", "examples.coding.tools"]
    code = cli.main(
        ["coding", turn["task"], "--thread", "coding-test", "--json", *tools],
        model=model,
    )
    assert code == 2
    [question] = json.loads(capsys.readouterr().out)["requests"]
    choice = turn["choices"][question["text"]]["option_id"]

    code = cli.resume(
        ["coding-test", "--answer", question["question_id"], choice, *tools],
        model=model,
    )
    assert code == 2
    pause = capsys.readouterr()
    assert pause.out == ""
    [line] = [line for line in pause.err.splitlines() if line.startswith("{")]
    approval = json.loads(line)
    assert approval["tool"] == "apply_changes"
    assert (
        "+    return (ordered[middle - 1] + ordered[middle]) / 2"
        in approval["args"]["patch"]
    )
    assert not suite_passes(copy / "project")

    code = cli.resume(
        ["coding-test", "--approve", approval["approval_id"], *tools],
        model=model,
    )
    assert code == 0
    assert capsys.readouterr().out == f"{answer}\n"
    assert suite_passes(copy / "project")


async def test_the_journey_fixes_the_toy_project_through_its_workspace(copy, tmp_path):
    turn, answer, model = journey_model()
    harness = Harness.from_dir(
        copy / "agents",
        model=model,
        tools=reference_tools("coding"),
        runtime="langgraph",
        home=tmp_path / "home",
        sandbox=FakeSandboxBackend(tmp_path / "sandboxes"),
    )
    status = await harness.run("coding", turn["task"])
    assert isinstance(status, Paused)
    [question] = status.requests
    assert isinstance(question, Question)
    status = await harness.resume(
        status,
        {question.question_id: Choice(answerer="Mi", **turn["choices"][question.text])},
    )
    assert isinstance(status, Paused)  # apply_changes waits for a person
    assert not suite_passes(copy / "project")  # the fix is only in the copy
    [request] = status.requests
    assert request.tool == "apply_changes"
    assert "+    return (ordered[middle - 1] + ordered[middle]) / 2" in str(
        request.args["patch"]
    )
    done = await harness.resume(
        status, {request.approval_id: Harness.approve(request, "Mi")}
    )
    assert isinstance(done, Finished)
    assert (done.result.status, done.result.answer) == ("done", answer)
    assert suite_passes(copy / "project")
    assert len(model.requests) == 7


def test_the_agent_uses_the_workspace_and_sandbox_through_its_file():
    from agents.agentfile import load_agent_file

    file = load_agent_file(reference_agent("coding") / "agents" / "coding.md")
    assert file.sandbox is not None and file.workspace == "../project"
    assert file.tools == ["check_python"]
    assert file.guardrails is not None and file.guardrails.redact


def test_check_python_reads_syntax_without_running_it():
    from examples.coding import tools

    assert tools.check_python("def f():\n    return 1\n") == "ok"
    assert tools.check_python("def f(:\n").startswith("syntax error on line 1")
    assert tools.check_python("raise SystemExit(3)\n") == "ok"  # never run
