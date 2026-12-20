"""PydanticAIModel beyond the P1 conformance test (#44): Vertex wiring, settings,
the concurrency limit, and failures that aren't one HTTP status."""

import asyncio

import pytest
from pydantic_ai.exceptions import (
    ModelAPIError,
    ModelConnectionError,
    ModelHTTPError,
    UnexpectedModelBehavior,
)
from pydantic_ai.messages import ModelResponse, RequestUsage, TextPart
from pydantic_ai.models.anthropic import AnthropicModel
from pydantic_ai.models.function import FunctionModel

from agents.messages import Msg
from agents.messages import TextPart as Text
from kernel.effects import ModelFailure, ToolSpec
from kernel.ports import ModelRequest
from ports.model import PydanticAIModel, _build

OK = ModelResponse(parts=[TextPart("ok")], usage=RequestUsage(input_tokens=3))


def ask(**settings):
    message = Msg(role="user", parts=[Text(text="hi")]).model_dump(mode="json")
    return ModelRequest(path=("llm:0",), messages=[message], settings=settings)


def model(fn, name="claude-sonnet-4-5"):
    return FunctionModel(fn, model_name=name)


def failing(error):
    def fn(messages, info):
        raise error

    return fn


async def test_settings_other_than_model_reach_the_provider():
    seen = []

    def fn(messages, info):
        seen.append(info.model_settings)
        return OK

    await PydanticAIModel(model(fn)).complete(ask(temperature=0.2, max_tokens=50))
    assert seen == [{"temperature": 0.2, "max_tokens": 50}]


async def test_anthropic_vertex_uses_the_vertex_client_from_the_environment(
    monkeypatch,
):
    monkeypatch.setenv("CLOUD_ML_REGION", "europe-west1")
    monkeypatch.setenv("ANTHROPIC_VERTEX_PROJECT_ID", "harness-test")
    built = _build("anthropic-vertex:claude-sonnet-5-5")
    assert isinstance(built, AnthropicModel)
    assert built.model_name == "claude-sonnet-5-5"
    client = built.client
    assert type(client).__name__ == "AsyncAnthropicVertex"
    assert (client.region, client.project_id) == ("europe-west1", "harness-test")


async def test_an_unknown_model_is_a_permanent_failure():
    port = PydanticAIModel(model(failing(AssertionError("not called"))))
    with pytest.raises(ModelFailure) as failure:
        await port.complete(ask(model="no-such-provider:small"))
    assert failure.value.kind == "permanent"
    assert "no-such-provider:small" in str(failure.value)


@pytest.mark.parametrize(
    ("error", "kind"),
    [
        (ModelConnectionError("m", "connection reset", phase="read"), "retryable"),
        (ModelHTTPError(408, "m"), "retryable"),
        (ModelHTTPError(413, "m"), "permanent"),
        (ModelAPIError("m", "no status"), "permanent"),
        (UnexpectedModelBehavior("empty response"), "permanent"),
    ],
)
async def test_failures_without_a_plain_status_map_too(error, kind):
    with pytest.raises(ModelFailure) as failure:
        await PydanticAIModel(model(failing(error))).complete(ask())
    assert failure.value.kind == kind


@pytest.mark.parametrize(
    ("statuses", "kind"), [((503, 400), "retryable"), ((400, 401), "permanent")]
)
async def test_when_every_model_fails_any_retryable_failure_makes_it_retryable(
    statuses, kind
):
    first, second = (model(failing(ModelHTTPError(s, f"m{s}"))) for s in statuses)
    port = PydanticAIModel(first, fallback=[second])
    with pytest.raises(ModelFailure) as failure:
        await port.complete(ask())
    assert failure.value.kind == kind


async def test_max_concurrency_limits_concurrent_calls():
    running, peak = 0, 0

    async def fn(messages, info):
        nonlocal running, peak
        running += 1
        peak = max(peak, running)
        await asyncio.sleep(0.01)
        running -= 1
        return OK

    port = PydanticAIModel(model(fn), max_concurrency=2)
    await asyncio.gather(*(port.complete(ask()) for _ in range(5)))
    assert peak == 2


async def test_a_model_without_a_price_has_no_cost():
    result = await PydanticAIModel(
        model(lambda m, i: OK, name="no-such-model")
    ).complete(ask())
    assert result.usage.input == 3
    assert result.usage.cost_usd is None


TOOL = ToolSpec(
    name="lookup",
    description="Look up a metric.",
    input_schema={"type": "object", "properties": {"metric": {"type": "string"}}},
)


def strict_seen(seen, reply=OK):
    def fn(messages, info):
        seen.append([t.strict for t in info.function_tools])
        if isinstance(reply, Exception):
            raise reply
        return reply

    return fn


def ask_with_tool():
    return ask().model_copy(update={"tools": [TOOL]})


@pytest.mark.parametrize(
    ("off", "strict"),
    [
        ("", True),
        ("claude-sonnet-4-5", False),
        ("other, claude-sonnet-4-5", False),
        ("claude-sonnet", True),
    ],
)
async def test_HARNESS_STRICT_OFF_names_the_models_that_get_no_strict_tools(
    monkeypatch, off, strict
):
    monkeypatch.setenv("HARNESS_STRICT_OFF", off)
    seen = []
    await PydanticAIModel(model(strict_seen(seen))).complete(ask_with_tool())
    assert seen == [[strict]]


async def test_a_provider_in_HARNESS_STRICT_OFF_turns_strict_off_only_for_its_models(
    monkeypatch,
):
    monkeypatch.setenv("HARNESS_STRICT_OFF", "anthropic-vertex")
    vertex, other = [], []
    port = PydanticAIModel(
        model(
            strict_seen(vertex, ModelConnectionError("m", "down", phase="read")),
            "anthropic-vertex:x",
        ),
        fallback=[model(strict_seen(other), "anthropic:x")],
    )
    await port.complete(ask_with_tool())
    assert (vertex, other) == ([[False]], [[True]])


async def test_strict_false_turns_strict_off_whatever_HARNESS_STRICT_OFF_says(
    monkeypatch,
):
    monkeypatch.delenv("HARNESS_STRICT_OFF", raising=False)
    seen = []
    await PydanticAIModel(model(strict_seen(seen)), strict=False).complete(
        ask_with_tool()
    )
    assert seen == [[False]]


async def test_cache_setting_is_resolved_for_the_fallback_candidate():
    from pydantic_ai.profiles import ModelProfile

    seen = []

    def respond(messages, info):
        seen.append(info.model_request_parameters.cache)
        return OK

    primary = FunctionModel(
        failing(ModelConnectionError("primary", "offline", phase="read"))
    )
    fallback = FunctionModel(respond, profile=ModelProfile(supports_cache=True))
    port = PydanticAIModel(primary, fallback=[fallback])

    assert (await port.complete(ask())).message == (
        await PydanticAIModel(fallback, cache=False).complete(ask())
    ).message
    assert seen == [True, None]


async def test_output_limit_defaults_and_ceiling_follow_each_candidate():
    from kernel.ports import Usage
    from ports.prices import price

    seen = []

    def unavailable(messages, info):
        seen.append(info.model_settings.get("max_tokens"))
        raise ModelConnectionError("claude", "down", phase="read")

    def fallback(messages, info):
        seen.append(info.model_settings.get("max_tokens"))
        return OK

    gemini = "gemini-2.5-pro"
    claude = model(unavailable)
    google = model(fallback, name=gemini)
    port = PydanticAIModel(claude, fallback=[google], max_concurrency=1)

    await port.complete(ask())
    assert seen == [4096, 8192]
    gemini_port = PydanticAIModel(google)
    claude_bound = PydanticAIModel(claude).ceiling(ask(max_tokens=seen[0]))
    gemini_bound = gemini_port.ceiling(ask(max_tokens=seen[1]))
    gemini_small = gemini_port.ceiling(ask(max_tokens=4096))
    assert claude_bound is not None
    assert gemini_bound is not None and gemini_small is not None
    assert port.ceiling(ask()) == max(claude_bound, gemini_bound)
    assert gemini_bound - gemini_small == price(gemini, Usage(output=4096))

    seen.clear()
    await port.complete(ask(max_tokens=50))
    assert seen == [50, 50]


async def test_model_instance_limit_is_the_default_for_its_ceiling():
    seen = []

    def fn(messages, info):
        seen.append(info.model_settings.get("max_tokens"))
        return OK

    port = PydanticAIModel(
        FunctionModel(fn, model_name="claude-sonnet-4-5", settings={"max_tokens": 300})
    )
    await port.complete(ask())
    assert seen == [300]
    assert port.ceiling(ask()) == port.ceiling(ask(max_tokens=300))


async def test_agent_file_passes_max_tokens_to_the_model(tmp_path):
    from agents.harness import Harness

    seen = []

    def fn(messages, info):
        seen.append(info.model_settings.get("max_tokens"))
        return OK

    (tmp_path / "lead.md").write_text(
        "---\ndescription: Lead\nmax_tokens: 321\n---\nSay ok.\n"
    )
    harness = Harness.from_dir(
        tmp_path, model=PydanticAIModel(model(fn)), home=tmp_path / "home"
    )
    await harness.run("lead", "hello")

    assert seen and set(seen) == {321}


async def test_request_selected_model_gets_its_own_output_limit(monkeypatch):
    seen = []

    def fn(messages, info):
        seen.append(info.model_settings.get("max_tokens"))
        return OK

    selected = "gemini-2.5-pro"
    monkeypatch.setattr(
        "ports.model._build",
        lambda candidate: model(fn, selected) if candidate == selected else candidate,
    )
    port = PydanticAIModel(model(fn))
    await port.complete(ask(model=selected))

    assert seen == [8192]
    assert port.ceiling(ask(model=selected)) == port.ceiling(
        ask(model=selected, max_tokens=8192)
    )


async def test_owner_output_defaults_match_the_provider_limit_and_ceiling(
    tmp_path, monkeypatch
):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "harness.toml").write_text(
        "max_output_tokens = 333\nreasoning_max_output_tokens = 444\n"
    )
    monkeypatch.setenv("HARNESS_REASONING_MAX_OUTPUT_TOKENS", "555")
    seen = []

    def fn(messages, info):
        seen.append(info.model_settings["max_tokens"])
        return OK

    selected = "gemini-2.5-pro"
    monkeypatch.setattr(
        "ports.model._build",
        lambda candidate: model(fn, selected) if candidate == selected else candidate,
    )
    port = PydanticAIModel(model(fn))
    await port.complete(ask())
    await port.complete(ask(model=selected))
    await port.complete(ask(max_tokens=90))

    assert seen == [333, 555, 90]
    assert port.ceiling(ask()) == port.ceiling(ask(max_tokens=333))
    assert port.ceiling(ask(model=selected)) == port.ceiling(
        ask(model=selected, max_tokens=555)
    )
