"""L2 (M1b, #54): Ollama, built by config only, through `PydanticAIModel`.

    just live    # with Ollama serving the pinned model at OLLAMA_BASE_URL

Out of `just check` (marker `live`). The model name comes from
HARNESS_OLLAMA_MODEL until #54 pins it in one place for `just live` and the
nightly workflow (#55). Ollama models have no price, so `cost_usd` is None.
"""

import os

from agents.harness import Harness
from agents.messages import Msg, TextPart, ToolCallPart
from agents.tools import tool
from kernel.ports import Finished
from ports.model import PydanticAIModel
from tests.live.test_vertex import LOOKUP, ask
from tests.support import LiveCall, RaisingModel, stub_xfail

MODEL = os.environ.get("HARNESS_OLLAMA_MODEL", "ollama:qwen3:1.7b")


def assert_unpriced(result):
    assert result.usage.input > 0 and result.usage.output > 0
    assert result.usage.cost_usd is None
    assert result.model


@stub_xfail("#54")
async def test_L2_text():
    result = await PydanticAIModel(MODEL).complete(
        ask("Reply with exactly one word: ready")
    )
    message = Msg.model_validate(result.message)
    text = " ".join(p.text for p in message.parts if isinstance(p, TextPart))
    assert "ready" in text.lower()
    assert_unpriced(result)


@stub_xfail("#54")
async def test_L2_tool_call():
    result = await PydanticAIModel(MODEL).complete(
        ask("Use the lookup tool to check the metric 'signups'.", tools=[LOOKUP])
    )
    calls = [
        p
        for p in Msg.model_validate(result.message).parts
        if isinstance(p, ToolCallPart)
    ]
    assert [(c.name, c.args) for c in calls] == [("lookup", {"metric": "signups"})]
    assert_unpriced(result)


@stub_xfail("#54")
async def test_L2_a_real_run_replays_with_no_live_call(tmp_path):
    def tools(live):
        @tool
        def lookup(metric: str) -> str:
            """Look up how a metric moved last week."""
            if not live:
                raise LiveCall("lookup")
            return f"{metric}: -18% week on week, all from paid search"

        return [lookup]

    agents = tmp_path / "agents"
    agents.mkdir()
    (agents / "analyst.md").write_text(
        "---\n"
        "description: Explains metric moves\n"
        f"model: {MODEL}\n"
        "tools: [lookup]\n"
        "---\n"
        "Use lookup, then give your final answer in one sentence.\n"
    )
    home = tmp_path / ".harness"
    harness = Harness.from_dir(
        agents, model=PydanticAIModel(MODEL), tools=tools(True), home=home
    )
    run = await harness.run("analyst", "Why did signups move last week?")
    assert isinstance(run, Finished) and run.result.status == "done"
    assert run.result.usage.input > 0 and run.result.usage.cost_usd is None

    again = Harness.from_dir(
        agents, model=RaisingModel(), tools=tools(False), home=home
    )
    report = await again.replay(run.run_id)
    assert report.result == run.result
    assert report.live_calls == 0 and report.first_divergence is None
