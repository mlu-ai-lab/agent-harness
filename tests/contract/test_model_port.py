"""P1: model port conformance over Pydantic AI's FunctionModel (no network).

Text, a tool call and thinking come back as one Msg shape; provider errors map to
ModelFailure(retryable | permanent); Usage carries tokens and cost;
CallLLM.settings["model"] picks the model; a fallback answers and is named in
ModelResult.model; strict mode is requested for tools.
"""

import pytest
from pydantic_ai.exceptions import ModelHTTPError
from pydantic_ai.messages import ModelResponse, RequestUsage, UserPromptPart
from pydantic_ai.messages import TextPart as ProviderText
from pydantic_ai.messages import ThinkingPart as ProviderThinking
from pydantic_ai.messages import ToolCallPart as ProviderToolCall

from agents.messages import Msg, TextPart, ThinkingPart, ToolCallPart
from kernel.effects import ModelFailure, ToolSpec
from kernel.ports import ModelRequest
from ports.model import PydanticAIModel
from ports.prices import price

pytestmark = pytest.mark.xfail(strict=True, raises=NotImplementedError, reason="#44")

SIGNATURE = "EqQBCkYIBxgCKkDx9+/w0Q=="
QUERY = ToolSpec(
    name="query_metrics",
    description="Query a metric, split by a dimension.",
    input_schema={
        "type": "object",
        "properties": {"by": {"type": "string"}},
        "required": ["by"],
        "additionalProperties": False,
    },
)


def request(*, settings=None, tools=(QUERY,)):
    return ModelRequest(
        path=("llm:0",),
        messages=[
            Msg(role="system", parts=[TextPart(text="You are an analyst.")]).model_dump(
                mode="json"
            ),
            Msg(role="user", parts=[TextPart(text="Why did signups drop?")]).model_dump(
                mode="json"
            ),
        ],
        tools=list(tools),
        settings=settings or {},
    )


class Recorded:
    """A FunctionModel function that records what it was sent."""

    def __init__(self, response=None, error=None):
        self.response, self.error = response, error
        self.calls = []

    def __call__(self, messages, info):
        self.calls.append((messages, info))
        if self.error is not None:
            raise self.error
        return self.response


ANSWER = ModelResponse(
    parts=[
        ProviderThinking(
            "Check the channel split first.",
            signature=SIGNATURE,
            provider_name="anthropic",
        ),
        ProviderText("Checking the channels."),
        ProviderToolCall("query_metrics", {"by": "channel"}, tool_call_id="toolu_01"),
    ],
    usage=RequestUsage(
        input_tokens=1200,
        output_tokens=80,
        cache_read_tokens=900,
        cache_write_tokens=100,
    ),
    finish_reason="tool_call",
    provider_response_id="msg_01",
)


async def test_P1_text_tool_call_and_thinking_come_back_as_one_msg(function_model):
    fn = Recorded(ANSWER)
    result = await PydanticAIModel(function_model(fn)).complete(request())
    message = Msg.model_validate(result.message)
    assert message.role == "assistant"
    assert message.parts == [
        ThinkingPart(
            text="Check the channel split first.",
            signature=SIGNATURE,
            provider="anthropic",
        ),
        TextPart(text="Checking the channels."),
        ToolCallPart(id="toolu_01", name="query_metrics", args={"by": "channel"}),
    ]
    assert result.response_id == "msg_01"
    assert result.finish_reason is not None
    assert result.model == "claude-sonnet-4-5"
    [(sent, _)] = fn.calls
    prompts = [
        p.content for m in sent for p in m.parts if isinstance(p, UserPromptPart)
    ]
    assert prompts == ["Why did signups drop?"]


async def test_P1_usage_carries_tokens_and_cost(function_model):
    result = await PydanticAIModel(function_model(Recorded(ANSWER))).complete(request())
    usage = result.usage
    assert (usage.input, usage.output, usage.cache_read, usage.cache_write) == (
        1200,
        80,
        900,
        100,
    )
    assert usage.cost_usd is not None and usage.cost_usd > 0
    assert usage.cost_usd == price(
        "claude-sonnet-4-5", usage.model_copy(update={"cost_usd": None})
    )


@pytest.mark.parametrize(
    ("status", "kind"),
    [
        (429, "retryable"),
        (500, "retryable"),
        (503, "retryable"),
        (529, "retryable"),
        (400, "permanent"),
        (401, "permanent"),
        (404, "permanent"),
    ],
)
async def test_P1_provider_errors_map_to_model_failure(function_model, status, kind):
    fn = Recorded(error=ModelHTTPError(status, "claude-sonnet-4-5", {"error": "x"}))
    with pytest.raises(ModelFailure) as failure:
        await PydanticAIModel(function_model(fn)).complete(request())
    assert failure.value.kind == kind


async def test_P1_settings_model_picks_the_model_per_call(function_model):
    default = Recorded(ANSWER)
    port = PydanticAIModel(function_model(default))
    # "test" is Pydantic AI's built-in TestModel: no network.
    result = await port.complete(request(settings={"model": "test"}, tools=()))
    assert result.model == "test"
    assert default.calls == []
    result = await port.complete(request())
    assert result.model == "claude-sonnet-4-5"
    assert len(default.calls) == 1


async def test_P1_a_fallback_answers_and_is_named(function_model):
    down = Recorded(error=ModelHTTPError(503, "primary-model", {"error": "overloaded"}))
    backup = Recorded(
        ModelResponse(parts=[ProviderText("From the backup.")], usage=RequestUsage())
    )
    port = PydanticAIModel(
        function_model(down, name="primary-model"),
        fallback=[function_model(backup, name="backup-model")],
    )
    result = await port.complete(request())
    assert result.model == "backup-model"
    assert Msg.model_validate(result.message).parts == [
        TextPart(text="From the backup.")
    ]
    assert len(down.calls) == len(backup.calls) == 1


@pytest.mark.parametrize("strict", [True, False])
async def test_P1_strict_mode_is_requested_for_tools(function_model, strict):
    fn = Recorded(ModelResponse(parts=[ProviderText("ok")], usage=RequestUsage()))
    await PydanticAIModel(function_model(fn), strict=strict).complete(request())
    [(_, info)] = fn.calls
    [tool] = info.function_tools
    assert (tool.name, tool.description, tool.parameters_json_schema) == (
        QUERY.name,
        QUERY.description,
        QUERY.input_schema,
    )
    assert (tool.strict is True) is strict
