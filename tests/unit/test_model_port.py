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
from kernel.effects import ModelFailure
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
