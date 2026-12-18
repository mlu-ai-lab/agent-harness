"""L3–L5 (building blocks, nightly): each reference agent on a real model (ADR 0068).

Skipped while no provider is configured: a provider API key (Claude, GPT or
Gemini, ADR 0064) or `HARNESS_LIVE_MODEL` for Claude on Vertex AI, which
`just live` sets. `HARNESS_REFERENCE_MODEL` picks the model outright. Each agent
runs from a fresh copy of its folder, as an agent author would run it.
"""

import json
import os
import re
import shutil
import subprocess
import sys

import pytest

from agents.harness import Harness
from kernel.context import RunContext
from kernel.effects import Choice, Decision, Question
from kernel.ports import Finished, Paused
from ports.model import PydanticAIModel
from tests.blocks import docker_missing, reference_agent, reference_tools

KEYS = {
    "ANTHROPIC_API_KEY": "anthropic:claude-sonnet-4-6",
    "OPENAI_API_KEY": "openai:gpt-5.4-nano",
    "GEMINI_API_KEY": "google-gla:gemini-3.1-flash-lite",
}


@pytest.fixture
def live_model():
    model = os.environ.get("HARNESS_REFERENCE_MODEL")
    model = model or next((m for k, m in KEYS.items() if os.environ.get(k)), None)
    model = model or os.environ.get("HARNESS_LIVE_MODEL")
    if model is None:
        pytest.skip("no provider key is set")
    return PydanticAIModel(model)


def copy_of(name, tmp_path):
    source = reference_agent(name)  # NotImplementedError until its ticket lands
    target = tmp_path / name
    shutil.copytree(source, target, ignore=shutil.ignore_patterns("__pycache__"))
    return target


async def finished(harness, status, *, pauses=5):
    """Answer the run's approvals and questions for up to `pauses` pauses."""
    for _ in range(pauses):
        if not isinstance(status, Paused):
            break
        answers: dict[str, Decision | Choice] = {}
        for request in status.requests:
            if isinstance(request, Question):
                answers[request.question_id] = (
                    Choice(option_id=request.recommended, answerer="live")
                    if request.recommended is not None
                    else Choice(text="Please use your best judgment.", answerer="live")
                )
            else:
                answers[request.approval_id] = Harness.approve(request, "live")
        status = await harness.resume(status, answers)
    assert isinstance(status, Finished), status
    assert status.result.status == "done", status.result
    return status.result


async def test_L3_coding_agent_makes_the_failing_test_pass(
    tmp_path, live_model, monkeypatch
):
    copy = copy_of("coding", tmp_path)
    monkeypatch.chdir(copy)  # its tools work on ./project, as `just run` runs them
    if missing := docker_missing():
        pytest.skip(f"the coding agent's sandbox needs Docker: {missing}")
    project = copy / "project"
    before = subprocess.run(
        [sys.executable, "-m", "pytest", "-q"],
        cwd=project,
        capture_output=True,
        check=False,
    )
    assert before.returncode != 0  # the toy project starts with a failing test
    harness = Harness.from_dir(
        copy / "agents",
        model=live_model,
        tools=reference_tools("coding"),
        runtime="langgraph",
        home=tmp_path / "home",
    )
    status = await harness.run("coding", "Make the project's failing test pass.")
    await finished(harness, status)
    after = subprocess.run(
        [sys.executable, "-m", "pytest", "-q"],
        cwd=project,
        capture_output=True,
        check=False,
    )
    assert after.returncode == 0, after.stdout


async def test_L4_recommender_recommends_real_new_items_and_answers(
    tmp_path, live_model
):
    copy = copy_of("recommender", tmp_path)
    checks = json.loads((copy / "data" / "checks.json").read_text())
    harness = Harness.from_dir(
        copy / "agents",
        model=live_model,
        tools=reference_tools("recommender"),
        home=tmp_path / "home",
    )
    status = await harness.run(
        "recommender", f"Recommend 5 items for user {checks['user']}."
    )
    answer = json.dumps((await finished(harness, status)).answer)
    named = set(re.findall(checks["item_pattern"], answer))
    assert named, answer
    assert named <= set(checks["items"])  # only real items
    assert not named & set(checks["seen"])  # each new to the user
    status = await harness.run("recommender", checks["question"])
    assert checks["answer"] in json.dumps((await finished(harness, status)).answer)


async def test_L5_chat_agent_uses_turn_one_in_turn_three(tmp_path, live_model):
    copy = copy_of("chat", tmp_path)
    harness = Harness.from_dir(
        copy / "agents",
        model=live_model,
        tools=reference_tools("chat"),
        runtime="langgraph",
        home=tmp_path / "home",
    )
    context = RunContext(user_id="live-user", tenant_id="live-tenant")
    turns = [
        "My sister Priya lives in Hobart. Please remember that.",
        "Suggest one birthday gift for someone who likes hiking.",
        "Which city should I ship my sister's gift to? One word.",
    ]
    answers = []
    for turn in turns:
        status = await harness.run("chat", turn, thread="chat-l5", context=context)
        answers.append(json.dumps((await finished(harness, status)).answer))
    assert "Hobart" in answers[2]
