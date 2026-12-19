"""The v4 threshold counts the request view while v3 runs keep their effect paths."""

import pytest

from agents.agentfile import Compaction
from agents.harness import Harness
from agents.toolloop import ToolLoopBrain, ToolLoopState
from agents.tools import tool
from kernel.agent import load_state
from kernel.brain import Pins
from kernel.effects import CallLLM
from kernel.ports import Finished, Paused
from tests.support import ScriptedModel, final, response, spec, text


class V3State(ToolLoopState):
    v: int = 3


class V3Brain(ToolLoopBrain):
    State = V3State

    def start(self, task, pins):
        return V3State.model_validate(super().start(task, pins).model_dump() | {"v": 3})


@pytest.mark.parametrize("pinned", [False, True], ids=["registered", "mcp"])
def test_large_tool_schema_triggers_a_summary_only_on_v4(pinned):
    large = spec("lookup").model_copy(
        update={"input_schema": {"type": "object", "description": "x" * 4000}}
    )
    brain = ToolLoopBrain(
        "helper",
        "",
        [] if pinned else [large],
        mcp=["catalogue"] if pinned else [],
        compaction=Compaction(threshold_tokens=500, keep_tokens=1),
    )
    pins = Pins(mcp={"catalogue": [large]}) if pinned else Pins()
    state = brain.fold_input(brain.start("first", pins), ["second"])
    [summary] = brain.decide(state)
    assert isinstance(summary, CallLLM)
    assert summary.effect_id == "summary:0"
    assert summary.tools == []

    legacy = load_state(brain, state.model_dump(mode="json") | {"v": 3})
    assert isinstance(legacy, ToolLoopState)
    assert legacy.v == 4
    [ordinary] = brain.decide(legacy)
    assert isinstance(ordinary, CallLLM)
    assert ordinary.effect_id == "llm:0"
    assert large in ordinary.tools

    continued = brain.continue_thread(legacy, "third", pins)
    [summary] = brain.decide(continued)
    assert isinstance(summary, CallLLM)
    assert summary.effect_id == "summary:0"


@tool
def lookup() -> str:
    """Look up the result."""
    return "oversized result " * 3000


@tool(risk="write", approval=True)
def publish() -> str:
    """Publish the result."""
    return "published"


def setup(tmp_path, brain_type, script, *, runtime="plain"):
    brain = brain_type(
        "helper",
        "",
        [lookup, publish],
        compaction=Compaction(
            trims=["clamp_oversized_messages"], threshold_tokens=3000, keep_tokens=1
        ),
    )
    model = ScriptedModel(script)
    return Harness([brain], model=model, home=tmp_path, runtime=runtime), model


async def test_trimmed_view_avoids_a_premature_summary(tmp_path):
    harness, model = setup(
        tmp_path,
        ToolLoopBrain,
        {
            ("llm:0",): response(calls=[("read", "lookup", {})]),
            ("llm:1",): final("done"),
            ("summary:0",): response("summary"),
        },
    )
    done = await harness.run("helper", "check the result")
    assert isinstance(done, Finished)
    assert done.result.answer == "done"
    assert [r.path for r in model.requests] == [("llm:0",), ("llm:1",)]
    assert len(text(model.requests[-1].messages[-1])) < len(lookup())
    report = await harness.replay(done.run_id)
    assert report.first_divergence is None and report.live_calls == 0


async def test_v3_pause_and_recording_keep_the_old_summary_path(tmp_path):
    script = {
        ("llm:0",): response(
            calls=[("read", "lookup", {}), ("publish", "publish", {})]
        ),
        ("summary:0",): response("summary"),
        ("llm:1",): final("done"),
    }
    old, _ = setup(tmp_path, V3Brain, script, runtime="langgraph")
    paused = await old.run("helper", "check and publish", thread="t")
    assert isinstance(paused, Paused)
    [request] = paused.requests

    current, model = setup(tmp_path, ToolLoopBrain, script, runtime="langgraph")
    done = await current.resume(
        paused, {request.approval_id: Harness.approve(request, "Mi")}
    )
    assert isinstance(done, Finished)
    assert done.result.answer == "done"
    assert [r.path for r in model.requests] == [("summary:0",), ("llm:1",)]
    report = await current.replay(done.run_id)
    assert report.first_divergence is None and report.live_calls == 0
    assert report.result.answer == "done"
