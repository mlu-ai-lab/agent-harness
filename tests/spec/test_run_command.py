"""U45 and U46 (#146, ADR 0065): `just run` from the shell (D2).

The command is `agents.cli.main(argv, model=...)`, run here in this process
with a scripted model and no network: the recipe calls it with no model, and
it builds the provider's (ADR 0067). Each test runs in a fresh folder holding
the agent files, as `just run` reads `./agents/`.
"""

import asyncio
import json
import shutil
from collections import defaultdict
from decimal import Decimal

import pytest

from agents.cli import main
from agents.harness import Harness
from agents.toolloop import ToolLoopBrain
from agents.tools import tool
from kernel.approval import args_hash
from kernel.effects import Decision, ModelFailure
from kernel.ports import Finished
from tests.support import (
    PRICE,
    ROOT,
    UNPRICED,
    USAGE,
    RaisingModel,
    ScriptedModel,
    response,
)

COUNTER = ROOT / "examples" / "counter" / "agents"
TOOLS = "examples.counter.demo"  # count_words
HERE = __name__  # this module's @tool functions, for --tools
TEXT = "the quick brown fox"
ASK = f"How many words in '{TEXT}'?"
FIELDS = {
    "type",
    "answer",
    "status",
    "is_error",
    "reason",
    "cost",
    "run_id",
    "thread_id",
}


@tool
def shout(text: str) -> str:
    """Shout a text"""
    return text.upper()


@tool
def whisper(text: str) -> str:
    """Whisper a text"""
    return text.lower()


@tool(approval=True)
def publish(text: str) -> str:
    """Publish a text"""
    return f"published {text}"


class Partial(ToolLoopBrain):
    """Reports how far it got when the run stops (the kernel's partial_answer hook)."""

    def partial_answer(self, state):
        return "partial"


def final(answer, usage=USAGE):
    return response(calls=[("call_0", "final_answer", {"answer": answer})], usage=usage)


def counter_script(usage=USAGE):
    return {
        ("llm:0",): response(
            calls=[("c0", "ask_counter", {"task": TEXT})], usage=usage
        ),
        ("agent:0.0", "llm:0"): response(
            calls=[("c0", "count_words", {"text": TEXT})], usage=usage
        ),
        ("agent:0.0", "llm:1"): final("4 words", usage),
        ("llm:1",): final("Counter said: 4 words", usage),
    }


def calling(tool_name, args):
    """A model that calls `tool_name` on every turn."""
    return ScriptedModel(defaultdict(lambda: response(calls=[("c0", tool_name, args)])))


@pytest.fixture
def folder(tmp_path, monkeypatch):
    """A fresh working folder with an empty `agents/`."""
    (tmp_path / "agents").mkdir()
    monkeypatch.chdir(tmp_path)
    return tmp_path


@pytest.fixture
def counter(folder):
    """The working folder holding examples/counter's agent files."""
    shutil.copytree(COUNTER, folder / "agents", dirs_exist_ok=True)
    return folder


def agent_file(folder, name, body="You help.", **front):
    lines = [f"{key}: {json.dumps(value)}" for key, value in front.items()]
    text = "\n".join(["---", "description: Helps", *lines, "---", body, ""])
    (folder / "agents" / f"{name}.md").write_text(text)


def run(capsys, *argv, model):
    code = main(list(argv), model=model)
    out, err = capsys.readouterr()
    return code, out, err


def run_json(capsys, *argv, model):
    code, out, err = run(capsys, *argv, "--json", model=model)
    return code, json.loads(out), err


# U45


def test_U45_prints_only_the_answer(counter, capsys):
    code, out, _ = run(
        capsys, "lead", ASK, "--tools", TOOLS, model=ScriptedModel(counter_script())
    )
    assert code == 0
    assert out == "Counter said: 4 words\n"


def test_U45_json_is_one_object(counter, capsys):
    code, out, _ = run(
        capsys,
        "lead",
        ASK,
        "--tools",
        TOOLS,
        "--json",
        model=ScriptedModel(counter_script()),
    )
    assert code == 0
    [line] = out.splitlines()
    result = json.loads(line)
    assert set(result) == FIELDS
    assert result["type"] == "result"
    assert result["answer"] == "Counter said: 4 words"
    assert result["status"] == "done"
    assert result["is_error"] is False
    assert result["reason"] is None
    assert Decimal(str(result["cost"])) == 4 * PRICE
    assert isinstance(result["run_id"], str) and result["run_id"]
    assert isinstance(result["thread_id"], str) and result["thread_id"]


def test_U45_both_runtimes_give_the_same_answer(counter, capsys):
    answers = []
    for runtime in ("plain", "langgraph"):
        code, result, _ = run_json(
            capsys,
            "lead",
            ASK,
            "--tools",
            TOOLS,
            "--runtime",
            runtime,
            model=ScriptedModel(counter_script()),
        )
        assert code == 0
        answers.append(result["answer"])
    assert answers == ["Counter said: 4 words"] * 2


def test_U45_tools_collects_every_tool_function_in_each_module(folder, capsys):
    agent_file(folder, "helper", tools=["shout", "whisper", "count_words"])
    model = ScriptedModel(
        {
            ("llm:0",): response(
                calls=[
                    ("c0", "shout", {"text": "Hi"}),
                    ("c1", "whisper", {"text": "Hi"}),
                    ("c2", "count_words", {"text": TEXT}),
                ]
            ),
            ("llm:1",): final("used three tools"),
        }
    )
    code, out, _ = run(
        capsys, "helper", "Go.", "--tools", HERE, "--tools", TOOLS, model=model
    )
    assert code == 0, out
    assert out == "used three tools\n"
    results = str(model.requests[-1].messages)
    assert "HI" in results and "'hi'" in results


@pytest.mark.parametrize("runtime", ["plain", "langgraph"])
def test_U45_a_missing_tool_fails_closed(counter, capsys, runtime):
    model = RaisingModel()
    code, out, err = run(capsys, "lead", ASK, "--runtime", runtime, model=model)
    assert code == 1
    assert out == ""
    assert "count_words" in err
    assert model.requests == []  # no model call


# U46


def test_U46_an_approval_pauses_and_exits_2(folder, capsys):
    agent_file(folder, "writer", tools=["publish"])
    script = {("llm:0",): response(calls=[("c0", "publish", {"text": "hi"})])}
    code, result, _ = run_json(
        capsys,
        "writer",
        "Publish hi.",
        "--tools",
        HERE,
        "--runtime",
        "langgraph",
        model=ScriptedModel(script),
    )
    assert code == 2
    assert result["status"] == "paused"
    assert result["is_error"] is False
    assert result["reason"] is None and result["answer"] is None
    assert Decimal(str(result["cost"])) == PRICE  # Paused.usage.cost_usd (U47)
    [request] = result["requests"]
    assert request["tool"] == "publish"
    assert request["args"] == {"text": "hi"}
    assert request["args_hash"] == args_hash("publish", {"text": "hi"})
    assert request["approval_id"]

    # The run and thread it names are the paused run: approving it finishes it.
    script[("llm:1",)] = final("published")
    harness = Harness.from_dir(
        "agents", model=ScriptedModel(script), tools=[publish], runtime="langgraph"
    )
    decision = Decision(approved=True, args_hash=request["args_hash"], approver="Mi")
    done = asyncio.run(
        harness.host.resume(result["thread_id"], {request["approval_id"]: decision})
    )
    assert isinstance(done, Finished)
    assert done.run_id == result["run_id"]
    assert done.result.answer == "published"


def test_U46_a_model_failure_exits_1(counter, capsys):
    model = ScriptedModel({("llm:0",): ModelFailure("permanent", "provider down")})
    code, result, _ = run_json(capsys, "lead", ASK, "--tools", TOOLS, model=model)
    assert code == 1
    assert result["status"] == "failed"
    assert result["is_error"] is True
    assert result["reason"] is None


def test_U46_a_spent_cost_cap_exits_3(folder, capsys):
    brain = f"{HERE}:Partial"
    agent_file(folder, "looper", tools=["shout"], max_cost_usd=0.015, brain=brain)
    code, result, _ = run_json(
        capsys,
        "looper",
        "Shout forever.",
        "--tools",
        HERE,
        model=calling("shout", {"text": "hi"}),
    )
    assert code == 3
    assert result["status"] == "stopped"
    assert result["is_error"] is True
    assert result["reason"] == "cost"
    assert result["answer"] == "partial"


def test_U46_max_steps_exits_3(folder, capsys):
    agent_file(folder, "looper", tools=["shout"], max_steps=3)
    code, result, _ = run_json(
        capsys,
        "looper",
        "Shout forever.",
        "--tools",
        HERE,
        model=calling("shout", {"text": "hi"}),
    )
    assert code == 3
    assert result["status"] == "stopped"
    assert result["reason"] == "steps"


def test_U46_a_spent_run_step_budget_exits_3(folder, capsys):
    # The run's step budget (500 by default) runs out before any agent's own:
    # ten children share it, each looping until its share is spent.
    agent_file(folder, "lead", delegates=["looper"], max_steps=10_000)
    agent_file(folder, "looper", tools=["shout"], max_steps=10_000)
    model = calling("shout", {"text": "hi"})
    asks = [(f"c{n}", "ask_looper", {"task": "Shout."}) for n in range(10)]
    model.script[("llm:0",)] = response(calls=asks)
    code, result, _ = run_json(
        capsys, "lead", "Shout forever.", "--tools", HERE, model=model
    )
    assert code == 3
    assert result["status"] == "stopped"
    assert result["reason"] == "steps"


def test_U46_a_model_with_no_price_gives_no_cost(counter, capsys):
    model = ScriptedModel(counter_script(UNPRICED))
    code, result, _ = run_json(capsys, "lead", ASK, "--tools", TOOLS, model=model)
    assert code == 0
    assert result["cost"] is None


def test_U46_model_replaces_the_agent_files_model(folder, capsys):
    agent_file(folder, "helper", model="file-model")
    for argv, expected in (((), "file-model"), (("--model", "cli-model"), "cli-model")):
        model = ScriptedModel({("llm:0",): final("ok")})
        code, out, _ = run(capsys, "helper", "Hi.", *argv, model=model)
        assert code == 0 and out == "ok\n"
        assert [r.settings["model"] for r in model.requests] == [expected]


def test_U46_without_json_a_run_with_no_answer_prints_nothing(folder, capsys):
    agent_file(folder, "writer", tools=["publish"])
    script = {("llm:0",): response(calls=[("c0", "publish", {"text": "hi"})])}
    code, out, err = run(
        capsys,
        "writer",
        "Publish hi.",
        "--tools",
        HERE,
        "--runtime",
        "langgraph",
        model=ScriptedModel(script),
    )
    assert code == 2
    assert out == ""
    assert "paused" in err


def test_U46_a_usage_error_exits_with_none_of_the_run_codes(folder, capsys):
    code, out, _ = run(capsys, "helper", model=RaisingModel())
    assert code not in (0, 1, 2, 3)
    assert out == ""
