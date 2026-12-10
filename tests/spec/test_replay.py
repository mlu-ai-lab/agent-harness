"""U37 and U38 (M1a): record and replay (E2, ADR 0026).

A recorded run with a tool call, a sub-agent and an approval replays to an
identical AgentResult with no live call, through model and tool ports that raise
on any call. Recordings are keyed by (thread, run, path, attempt); replay serves
the last attempt; a replayed completed step records nothing twice. A replay with
one changed agent reports the first effect whose request differs.
"""

from collections import Counter

import pytest

from agents.harness import Harness
from agents.tools import tool
from contract.sqlite import SQLiteRecordingStore
from kernel.effects import CallLLM, CallTool, EffectResult, ToolCall
from kernel.ids import RunScope
from kernel.observer import EffectContext
from kernel.ports import Finished, ModelRequest, Paused, ToolContext, Usage
from ports.replay import Recorder, ReplayModel, ReplayReport, ReplayTools
from tests.support import (
    AutoHuman,
    LiveCall,
    RaisingModel,
    ScriptedModel,
    response,
    spec,
)

pytestmark = pytest.mark.xfail(strict=True, raises=NotImplementedError, reason="#48")

TASK = "Why did signups drop?"
LEAD = """---
description: Investigates a metric drop
model: {model}
tools: [lookup, publish]
delegates: [helper]
---
You investigate metric drops.
"""
HELPER = """---
description: Checks data quality
model: model-a
---
{prompt}
"""
SCRIPT = {
    ("llm:0",): response(
        calls=[
            ("call_0", "lookup", {"metric": "signups"}),
            ("call_1", "ask_helper", {"task": "Check the signups data."}),
        ]
    ),
    ("agent:0.1", "llm:0"): response(
        calls=[("call_0", "final_answer", {"answer": "The data is clean."})]
    ),
    ("llm:1",): response(
        calls=[("call_0", "publish", {"text": "Signups fell on paid search."})]
    ),
    ("llm:2",): response(
        calls=[("call_0", "final_answer", {"answer": "Published: paid search."})]
    ),
}
RECORDED_PATHS = {
    ("llm:0",),
    ("tool:0.0",),
    ("agent:0.1", "llm:0"),
    ("llm:1",),
    ("tool:1.0",),
    ("llm:2",),
}


def tools(*, live=True):
    """The run's tools; with live=False, the same tools raising on any call."""

    @tool
    def lookup(metric: str) -> str:
        """Look up how a metric moved."""
        if not live:
            raise LiveCall("lookup")
        return f"{metric}: -41% on paid search"

    @tool(risk="write", approval=True)
    def publish(text: str) -> str:
        """Publish a report."""
        if not live:
            raise LiveCall("publish")
        return "published"

    return [lookup, publish]


def write_agents(folder, *, model="model-a", prompt="You check data quality."):
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "lead.md").write_text(LEAD.format(model=model))
    (folder / "helper.md").write_text(HELPER.format(prompt=prompt))
    return folder


async def record(tmp_path, runtime="plain"):
    agents = write_agents(tmp_path / "agents")
    harness = Harness.from_dir(
        agents,
        model=ScriptedModel(SCRIPT),
        tools=tools(),
        human=AutoHuman() if runtime == "plain" else None,
        runtime=runtime,
        home=tmp_path / ".harness",
    )
    return agents, harness


def replayer(tmp_path, agents):
    model = RaisingModel()
    harness = Harness.from_dir(
        agents,
        model=model,
        tools=tools(live=False),
        human=AutoHuman(),
        home=tmp_path / ".harness",
    )
    return harness, model


async def test_U37_a_recorded_run_replays_with_no_live_call(tmp_path):
    agents, harness = await record(tmp_path)
    recorded = await harness.run("lead", TASK)
    assert isinstance(recorded, Finished)
    assert recorded.result.answer == "Published: paid search."
    again, model = replayer(tmp_path, agents)
    report = await again.replay(recorded.run_id)
    assert report == ReplayReport(
        result=recorded.result, first_divergence=None, live_calls=0
    )
    assert model.requests == []


async def test_U37_recordings_are_keyed_by_attempt_and_replay_serves_the_last(
    tmp_path,
):
    store = SQLiteRecordingStore(tmp_path / "harness.sqlite")
    recorder = Recorder(store)
    llm = CallLLM(
        effect_id="llm:0",
        messages=[{"role": "user", "parts": [{"type": "text", "text": TASK}]}],
        settings={"model": "model-a"},
    )
    lookup = CallTool(
        effect_id="tool:1.0",
        call=ToolCall(id="call_0", name="lookup", args={"metric": "signups"}),
    )
    answers = {1: response("first try"), 2: response("second try")}
    for attempt in (1, 2, 2):  # the repeated attempt records nothing new
        recorder.effect_finished(
            EffectContext(thread_id="t", run_id="r", path=("llm:0",), attempt=attempt),
            llm,
            EffectResult(
                effect_id="llm:0", value=answers[attempt].model_dump(mode="json")
            ),
            answers[attempt].usage,
        )
        recorder.effect_finished(
            EffectContext(
                thread_id="t", run_id="r", path=("tool:1.0",), attempt=attempt
            ),
            lookup,
            EffectResult(effect_id="tool:1.0", value=f"result {attempt}"),
            Usage(),
        )
    rows = store.run("r")
    assert sorted((r.path, r.attempt, r.kind) for r in rows) == [
        (("llm:0",), 1, "model"),
        (("llm:0",), 2, "model"),
        (("tool:1.0",), 1, "tool"),
        (("tool:1.0",), 2, "tool"),
    ]
    assert all((r.thread_id, r.run_id) == ("t", "r") for r in rows)
    model = await ReplayModel(store, "r").complete(
        ModelRequest(
            path=("llm:0",),
            messages=llm.messages,
            tools=llm.tools,
            settings=llm.settings,
        )
    )
    assert model == answers[2]
    scope = RunScope(thread_id="t2", run_id="r2", path=("tool:1.0",))
    value = await ReplayTools(store, "r").run(
        lookup.call,
        ToolContext(scope=scope, idempotency_key="k", attempt=1, spec=spec("lookup")),
    )
    assert value == "result 2"


async def test_U37_a_replayed_completed_step_records_nothing_twice(tmp_path):
    _, harness = await record(tmp_path, runtime="langgraph")
    paused = await harness.run("lead", TASK)
    assert isinstance(paused, Paused)
    answers = {r.approval_id: harness.approve(r, "mi") for r in paused.requests}
    done = await harness.resume(paused, answers)
    assert isinstance(done, Finished) and done.result.status == "done"
    rows = SQLiteRecordingStore(harness.database).run(done.run_id)
    assert Counter(r.path for r in rows) == Counter(RECORDED_PATHS)
    assert {r.attempt for r in rows} == {1}


async def test_U38_replay_with_one_change_reports_the_first_divergence(tmp_path):
    agents, harness = await record(tmp_path)
    recorded = await harness.run("lead", TASK)
    assert isinstance(recorded, Finished)

    again, model = replayer(tmp_path, agents)
    unchanged = await again.replay(recorded.run_id)
    assert unchanged == ReplayReport(
        result=recorded.result, first_divergence=None, live_calls=0
    )

    # A sub-agent's prompt file: its first model call diverges; every earlier
    # effect, the parent's first model call included, comes from the recording.
    prompt = write_agents(tmp_path / "prompt", prompt="You audit data quality.")
    report = await again.replay(recorded.run_id, change=[prompt / "helper.md"])
    assert report == ReplayReport(
        result=None, first_divergence=("agent:0.1", "llm:0"), live_calls=0
    )

    # The parent's model: its first model call diverges.
    other = write_agents(tmp_path / "model", model="model-b")
    report = await again.replay(recorded.run_id, change=[other / "lead.md"])
    assert report == ReplayReport(
        result=None, first_divergence=("llm:0",), live_calls=0
    )
    assert model.requests == []
