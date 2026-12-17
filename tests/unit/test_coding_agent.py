"""The coding reference agent (B1, #157): `just run` fixes its toy project.

The command runs in-process, as U45 does, from a fresh copy of examples/coding/
with a scripted model: the same script J1's journey drives
(verify-agent-harness's journeys/coding.json).
"""

import json
import shutil
import subprocess
import sys

import pytest

from agents.cli import main
from tests.blocks import reference_agent
from tests.support import ROOT, ScriptedModel, response

JOURNEY = ROOT / ".claude" / "skills" / "verify-agent-harness" / "scripts" / "journeys"
TOOLS = "examples.coding.tools"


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
    return turn["task"], spec["answer"], ScriptedModel(script)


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


def test_just_run_fixes_the_toy_project(copy, capsys):
    task, answer, model = journey_model()
    code = main(["coding", task, "--tools", TOOLS, "--json"], model=model)
    out = json.loads(capsys.readouterr().out)
    assert (code, out["status"], out["answer"]) == (0, "done", answer)
    assert suite_passes(copy / "project")
    assert len(model.requests) == 5


def test_the_tools_stay_inside_the_project(copy):
    from examples.coding import tools

    (copy / "secret.txt").write_text("outside")
    assert tools.read_file("../secret.txt").startswith("error:")
    assert tools.write_file("../escaped.txt", "x").startswith("error:")
    assert tools.edit_file("../secret.txt", "outside", "in").startswith("error:")
    assert tools.list_directory("..").startswith("error:")
    assert not (copy / "escaped.txt").exists()
    assert (copy / "secret.txt").read_text() == "outside"


def test_an_edit_needs_one_exact_match(copy):
    from examples.coding import tools

    before = (copy / "project" / "stats.py").read_text()
    assert "appears 0 times" in tools.edit_file("stats.py", "no such text", "x")
    assert "appears" in tools.edit_file("stats.py", "values", "xs")  # many times
    assert (copy / "project" / "stats.py").read_text() == before


def test_the_tools_list_read_and_test_the_project(copy):
    from examples.coding import tools

    assert tools.list_directory().splitlines() == ["stats.py", "test_stats.py"]
    assert "def median" in tools.read_file("stats.py")
    assert tools.run_tests().startswith("exit code 1\n")
    assert "test_even_count" in tools.run_tests()
