"""The E2 recording keeps a redacted copy while live execution sees original input."""

import pytest

from agents.harness import Harness
from agents.toolloop import ToolLoopBrain
from agents.tools import tool
from kernel.ports import Finished, Paused
from runtimes.wiring import Backend
from tests.support import AutoHuman, ScriptedModel, final, response

SECRET = "ghp_" + "Ab9c" * 9
REDACTED = "[redacted:github_token]"


@pytest.mark.parametrize("runtime", ["plain", "langgraph"])
async def test_recorded_input_outcomes_and_arguments_replay_redacted(tmp_path, runtime):
    executed = []

    @tool(risk="write", approval=True)
    def publish(value: str) -> str:
        """Publish text."""
        executed.append(value)
        return value

    model = ScriptedModel(
        {
            ("llm:0",): response(calls=[("c0", "publish", {"value": SECRET})]),
            ("llm:1",): final(SECRET),
        }
    )
    h = Harness(
        [ToolLoopBrain("lead", "Publish the text.", [publish])],
        model=model,
        tools=[publish],
        runtime=runtime,
        home=tmp_path,
        human=AutoHuman() if runtime == "plain" else None,
    )
    status = await h.run("lead", SECRET)
    if isinstance(status, Paused):
        [request] = status.requests
        status = await h.resume(
            status, {request.approval_id: h.approve(request, "reviewer")}
        )
    assert isinstance(status, Finished)
    assert status.result.answer == SECRET
    assert executed == [SECRET]

    store = Backend(h.database).recordings
    started = store.started(status.run_id)
    assert started is not None
    assert started.task == REDACTED
    assert started.finished is not None and started.finished.answer == REDACTED
    recordings = store.run(status.run_id)
    for row in (*recordings, *store.effects(status.run_id)):
        assert SECRET not in row.model_dump_json()
    for row in recordings:
        if row.path in (("llm:0",), ("tool:0.0",)):
            assert isinstance(row.result, dict)
            assert row.result["redacted_request"] is True
    assert SECRET not in h.record(status.run_id).model_dump_json()

    replay = await h.replay(status.run_id)
    assert replay.first_divergence is None
    assert replay.live_calls == 0
    assert replay.result is not None and replay.result.answer == REDACTED
    assert executed == [SECRET]
