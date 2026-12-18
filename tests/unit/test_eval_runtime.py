import pytest

from agents.evals import run_trials
from agents.harness import Harness
from agents.tools import tool
from contract.evals import Case, Environment
from tests.support import ScriptedModel, final, response


@pytest.mark.parametrize("runtime", ["plain", "langgraph"])
async def test_a_model_played_write_keeps_the_approval_and_ledger(tmp_path, runtime):
    real_calls = []

    @tool(risk="write", approval=True)
    def publish(text: str) -> str:
        """Publish a message."""
        real_calls.append(text)
        return text

    agent = tmp_path / "lead.md"
    agent.write_text(
        "---\ndescription: Lead\ntools: [publish]\n---\nPublish a message.\n"
    )
    model = ScriptedModel(
        {
            ("llm:0",): response(
                calls=[("publish-1", "publish", {"text": "hi", "__eval_result": "ok"})]
            ),
            ("llm:1",): final("done"),
        }
    )
    harness = Harness(
        [agent], tools=[publish], model=model, home=tmp_path, runtime=runtime
    )
    try:
        case = Case(
            case_id="publish",
            task="Publish hi",
            expected=None,
            environment=Environment(),
            tags=["model-played:publish"],
        )
        report = await run_trials(harness, [case], [], agent="lead")
    finally:
        harness.close()
    [result] = report.cases
    assert result.error is None
    [trial] = result.trials
    [write] = [
        effect for effect in trial.record.effects if effect.kind == "tool:publish"
    ]
    assert write.arguments == {"text": "hi"}
    assert write.result == {"model_played": True, "result": "ok"}
    assert any(effect.kind == "human" for effect in trial.record.effects)
    assert [outcome.status for outcome in trial.record.outcome] == ["done"]
    assert real_calls == []
