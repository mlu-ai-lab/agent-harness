"""L1 (M1a, nightly): real calls through `PydanticAIModel`, one set per provider:
Claude on Vertex AI (Google Application Default Credentials, no key file), and on
an API key, Claude ("anthropic:"), GPT ("openai:") and Gemini on Google AI Studio
("google-gla:") (ADR 0064).

    just live -k gemini

Out of `just check` (marker `live`). Each provider's model has a default here and
an override in the environment; a provider on a key is skipped while its key is
unset, so `just live` runs the providers this machine has keys for. The last test
is M1a's "done when": an agent answers through the real model, and that run
replays from its recording with zero live calls.
"""

import os
from dataclasses import dataclass

import pytest

from agents.harness import Harness
from agents.messages import Msg, TextPart, ThinkingPart, ToolCallPart, ToolResultPart
from agents.tools import tool
from kernel.effects import ToolSpec
from kernel.ports import Finished, ModelRequest
from ports.model import PydanticAIModel
from tests.support import LiveCall, RaisingModel


@dataclass(frozen=True)
class Provider:
    id: str  # the test id `just live -k <id>` selects
    model: str
    key: str | None  # the variable holding its API key; None for Vertex (ADC)
    # OpenAI may answer without a reasoning item; the others always sign their thinking.
    reasoning_optional: bool = False


PROVIDERS = [
    Provider(
        "vertex",
        os.environ.get("HARNESS_LIVE_MODEL", "anthropic-vertex:claude-sonnet-5-5"),
        None,
    ),
    Provider(
        "anthropic",
        os.environ.get("HARNESS_ANTHROPIC_MODEL", "anthropic:claude-sonnet-4-6"),
        "ANTHROPIC_API_KEY",
    ),
    Provider(
        "openai",
        os.environ.get("HARNESS_OPENAI_MODEL", "openai:gpt-5.4-nano"),
        "OPENAI_API_KEY",
        reasoning_optional=True,
    ),
    Provider(
        "gemini",
        os.environ.get("HARNESS_GEMINI_MODEL", "google-gla:gemini-3.1-flash-lite"),
        "GEMINI_API_KEY",
    ),
]
THINKING = {"thinking": "low", "max_tokens": 4096}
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


@pytest.fixture(params=PROVIDERS, ids=[p.id for p in PROVIDERS])
def provider(request) -> Provider:
    given = request.param
    if given.key and not os.environ.get(given.key):
        pytest.skip(f"{given.key} is unset")
    return given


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


def signatures(message: Msg) -> list[str]:
    """The reasoning signatures a reply carries: on its thinking parts (Claude's
    signatures, OpenAI's encrypted reasoning) or, for Gemini, as thought signatures
    in the provider fields `provider_raw` keeps per part."""
    signed = [p.signature for p in message.parts if isinstance(p, ThinkingPart)]
    raw = message.provider_raw if isinstance(message.provider_raw, dict) else {}
    extras = raw.get("parts")
    for extra in extras if isinstance(extras, list) else ():
        details = extra.get("provider_details") if isinstance(extra, dict) else None
        if isinstance(details, dict):
            signed.append(details.get("thought_signature"))
    return [s for s in signed if s]


async def test_L1_text(provider):
    result = await PydanticAIModel(provider.model).complete(
        ask("Reply with exactly one word: ready")
    )
    message = Msg.model_validate(result.message)
    text = " ".join(p.text for p in message.parts if isinstance(p, TextPart))
    assert "ready" in text.lower()
    assert_priced(result)


async def test_L1_tool_call(provider):
    result = await PydanticAIModel(provider.model).complete(
        ask("Use the lookup tool to check the metric 'signups'.", tools=[LOOKUP])
    )
    calls = [
        p
        for p in Msg.model_validate(result.message).parts
        if isinstance(p, ToolCallPart)
    ]
    assert [(c.name, c.args) for c in calls] == [("lookup", {"metric": "signups"})]
    assert_priced(result)


async def test_L1_thinking_round_trip(provider):
    port = PydanticAIModel(provider.model)
    first = await port.complete(
        ask("Think, then use lookup on 'signups'.", tools=[LOOKUP], settings=THINKING)
    )
    reply = Msg.model_validate(first.message)
    if not signatures(reply) and provider.reasoning_optional:
        pytest.skip(f"{provider.model} answered without a reasoning item")
    assert signatures(reply)
    [call] = [p for p in reply.parts if isinstance(p, ToolCallPart)]
    result = Msg(
        role="tool",
        parts=[ToolResultPart(call_id=call.id, parts=[TextPart(text="signups: -18%")])],
    )
    # The signed reply goes back as stored; the provider must accept it.
    second = await port.complete(
        ask(
            "Summarise in one sentence.",
            tools=[LOOKUP],
            settings=THINKING,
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


async def test_L1_a_real_run_replays_with_no_live_call(tmp_path, provider):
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
        f"model: {provider.model}\n"
        "tools: [lookup]\n"
        "---\n"
        "Use lookup, then give your final answer in one sentence.\n"
    )
    home = tmp_path / ".harness"
    harness = Harness.from_dir(
        agents, model=PydanticAIModel(provider.model), tools=tools(True), home=home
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
