"""L1 (M1a, nightly): real calls through `PydanticAIModel`, starting with Claude on
Vertex AI with Google Application Default Credentials and no key file.

    doppler run -- uv run pytest -m live

Out of `just check` (marker `live`). The model comes from HARNESS_LIVE_MODEL; the
Vertex project and region from the environment variables #44 documents. The last
test is M1a's "done when": an agent answers through the real model, and that run
replays from its recording with zero live calls.
"""

import os

import pytest

from agents.harness import Harness
from agents.messages import Msg, TextPart, ThinkingPart, ToolCallPart, ToolResultPart
from agents.tools import tool
from kernel.effects import ModelFailure, ToolSpec
from kernel.ports import Finished, ModelRequest
from ports.model import PydanticAIModel
from tests.support import LiveCall, RaisingModel

# Strict tool schemas are Vertex's `structured_outputs` feature, which the project's
# organisation policy disallows today (ADR 0041).
STRICT_TOOLS = pytest.mark.xfail(
    strict=True, raises=ModelFailure, reason="Vertex org policy: structured_outputs"
)

MODEL = os.environ.get("HARNESS_LIVE_MODEL", "anthropic-vertex:claude-sonnet-5-5")
LOOKUP = ToolSpec(
    name="lookup",
    description="Look up how a metric moved last week.",
    input_schema={
        "type": "object",
        "properties": {"metric": {"type": "string"}},
        "required": ["metric"],
        "additionalProperties": False,
    },
)


def ask(text, *, tools=(), settings=None, history=()):
    return ModelRequest(
        path=("llm:0",),
        messages=[
            *history,
            Msg(role="user", parts=[TextPart(text=text)]).model_dump(mode="json"),
        ],
        tools=list(tools),
        settings=settings or {},
    )


def assert_priced(result):
    usage = result.usage
    assert usage.input > 0 and usage.output > 0
    assert usage.cost_usd is not None and usage.cost_usd > 0
    assert result.model


async def test_L1_text():
    result = await PydanticAIModel(MODEL).complete(
        ask("Reply with exactly one word: ready")
    )
    message = Msg.model_validate(result.message)
    text = " ".join(p.text for p in message.parts if isinstance(p, TextPart))
    assert "ready" in text.lower()
    assert_priced(result)


@STRICT_TOOLS
async def test_L1_tool_call():
    result = await PydanticAIModel(MODEL).complete(
        ask("Use the lookup tool to check the metric 'signups'.", tools=[LOOKUP])
    )
    calls = [
        p
        for p in Msg.model_validate(result.message).parts
        if isinstance(p, ToolCallPart)
    ]
    assert [(c.name, c.args) for c in calls] == [("lookup", {"metric": "signups"})]
    assert_priced(result)


@STRICT_TOOLS
async def test_L1_thinking_round_trip():
    port = PydanticAIModel(MODEL)
    settings = {"thinking": "low", "max_tokens": 4096}
    first = await port.complete(
        ask("Think, then use lookup on 'signups'.", tools=[LOOKUP], settings=settings)
    )
    reply = Msg.model_validate(first.message)
    thinking = [p for p in reply.parts if isinstance(p, ThinkingPart)]
    assert thinking and all(p.signature for p in thinking)
    [call] = [p for p in reply.parts if isinstance(p, ToolCallPart)]
    result = Msg(
        role="tool",
        parts=[ToolResultPart(call_id=call.id, parts=[TextPart(text="signups: -18%")])],
    )
    # The signed thinking part goes back unchanged; the provider must accept it.
    second = await port.complete(
        ask(
            "Summarise in one sentence.",
            tools=[LOOKUP],
            settings=settings,
            history=[
                Msg(role="user", parts=[TextPart(text="Check signups.")]).model_dump(
                    mode="json"
                ),
                first.message,
                result.model_dump(mode="json"),
            ],
        )
    )
    assert any(
        isinstance(p, TextPart) and p.text
        for p in Msg.model_validate(second.message).parts
    )
    assert_priced(second)


@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="Vertex org policy: structured_outputs; #49 run usage totals",
)
async def test_L1_a_real_run_replays_with_no_live_call(tmp_path):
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
    assert "paid search" in str(run.result.answer).lower()
    assert run.result.usage.cost_usd is not None and run.result.usage.cost_usd > 0

    again = Harness.from_dir(
        agents, model=RaisingModel(), tools=tools(False), home=home
    )
    report = await again.replay(run.run_id)
    assert report.result == run.result
    assert report.live_calls == 0 and report.first_divergence is None
