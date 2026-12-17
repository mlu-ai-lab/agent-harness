"""Providers on an API key (P1, #55, ADR 0064): "anthropic:<model>", "openai:<model>"
and "google-gla:<model>" (Gemini on Google AI Studio) through Pydantic AI's own
providers, with the key read from ANTHROPIC_API_KEY, OPENAI_API_KEY or GEMINI_API_KEY.

A fake server speaking each provider's API stands in for it (L1 runs the real one),
found through the base URL variable each SDK reads. The key reaches the provider in
its auth header and nowhere else: not in a request body the model sees, a result, a
failure, a span or a run's stored record.
"""

import base64
import json
from dataclasses import dataclass
from typing import Any

import pytest
from pydantic_ai.models.function import FunctionModel

from agents.harness import Harness
from agents.messages import Msg, TextPart, ThinkingPart, ToolCallPart, ToolResultPart
from agents.tools import tool
from kernel.effects import ModelFailure, ToolSpec
from kernel.ports import Finished, ModelRequest
from ports.model import PydanticAIModel
from ports.otel import OpenTelemetryObserver
from tests.support import LiveCall, RaisingModel, span_capture
from tests.unit.fake_api import SSE, FakeAPI

KEY = "test-key-7f3a9c-never-shown"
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
USAGE = (12, 3)  # input and output tokens in every scripted reply


@dataclass(frozen=True)
class Provider:
    """One provider's wire format, as much of it as these tests script and read: each
    subclass gives `path`, `key_sent`, `text`, `calls`, `strict_sent` and `error`."""

    model: str
    key_env: str
    base_url_env: str
    base_path: str  # appended to the fake's URL for the base URL variable


class Anthropic(Provider):
    def path(self):
        return "/v1/messages"

    def key_sent(self, headers):
        bearer = headers.get("authorization", "").removeprefix("Bearer ")
        return headers.get("x-api-key") or bearer or None

    def _reply(self, blocks, stop):
        """Streamed: the SDK streams a request whose default max_tokens is large."""
        message = {
            "id": "msg_1",
            "type": "message",
            "role": "assistant",
            "model": self.model.partition(":")[2],
            "content": [],
            "stop_reason": None,
            "stop_sequence": None,
            "usage": {"input_tokens": USAGE[0], "output_tokens": 0},
        }
        events: list[tuple[str, Any]] = [("message_start", {"message": message})]
        for index, (block, delta) in enumerate(blocks):
            events += [
                ("content_block_start", {"index": index, "content_block": block}),
                ("content_block_delta", {"index": index, "delta": delta}),
                ("content_block_stop", {"index": index}),
            ]
        events += [
            (
                "message_delta",
                {
                    "delta": {"stop_reason": stop, "stop_sequence": None},
                    "usage": {"output_tokens": USAGE[1]},
                },
            ),
            ("message_stop", {}),
        ]
        return SSE([(name, {"type": name, **data}) for name, data in events])

    def text(self, text):
        block = {"type": "text", "text": ""}
        return self._reply([(block, {"type": "text_delta", "text": text})], "end_turn")

    def calls(self, *calls):
        blocks = [
            (
                {"type": "tool_use", "id": id, "name": name, "input": {}},
                {"type": "input_json_delta", "partial_json": json.dumps(args)},
            )
            for name, args, id in calls
        ]
        return self._reply(blocks, "tool_use")

    def strict_sent(self, body):
        return all(t.get("strict") is True for t in body["tools"])

    def error(self):
        message = {"type": "invalid_request_error", "message": "bad request"}
        return {"type": "error", "error": message}


class OpenAI(Provider):
    def path(self):
        return "/v1/responses"

    def key_sent(self, headers):
        return headers.get("authorization", "").removeprefix("Bearer ") or None

    def _reply(self, output):
        return {
            "id": "resp_1",
            "object": "response",
            "created_at": 0,
            "status": "completed",
            "model": self.model.partition(":")[2],
            "output": output,
            "parallel_tool_calls": True,
            "tool_choice": "auto",
            "tools": [],
            "usage": {
                "input_tokens": USAGE[0],
                "output_tokens": USAGE[1],
                "total_tokens": sum(USAGE),
                "input_tokens_details": {"cached_tokens": 0},
                "output_tokens_details": {"reasoning_tokens": 0},
            },
        }

    def text(self, text):
        content = [{"type": "output_text", "text": text, "annotations": []}]
        return self._reply(
            [
                {
                    "type": "message",
                    "id": "msg_1",
                    "role": "assistant",
                    "status": "completed",
                    "content": content,
                }
            ]
        )

    def calls(self, *calls, reasoning=()):
        return self._reply(
            [
                *reasoning,
                *(
                    {
                        "type": "function_call",
                        "id": f"fc_{id}",
                        "call_id": id,
                        "name": name,
                        "arguments": json.dumps(args),
                        "status": "completed",
                    }
                    for name, args, id in calls
                ),
            ]
        )

    def strict_sent(self, body):
        return all(t.get("strict") is True for t in body["tools"])

    def error(self):
        return {"error": {"message": "bad request", "type": "invalid_request_error"}}


class Gemini(Provider):
    def path(self):
        # Pydantic AI 2.82 keeps Gemini on `v1beta`, the version that serves context
        # caching, though google-genai 3 defaults to `v1` (#156).
        return f"/v1beta/models/{self.model.partition(':')[2]}:generateContent"

    def key_sent(self, headers):
        return headers.get("x-goog-api-key")

    def _reply(self, parts):
        return {
            "candidates": [
                {
                    "content": {"role": "model", "parts": parts},
                    "finishReason": "STOP",
                    "index": 0,
                }
            ],
            "usageMetadata": {
                "promptTokenCount": USAGE[0],
                "candidatesTokenCount": USAGE[1],
                "totalTokenCount": sum(USAGE),
            },
            "modelVersion": self.model.partition(":")[2],
            "responseId": "r1",
        }

    def text(self, text):
        return self._reply([{"text": text}])

    def calls(self, *calls, thought=None):
        parts = [
            {"functionCall": {"name": name, "args": args, "id": id}}
            for name, args, id in calls
        ]
        if thought is not None:  # Gemini signs the first call of a turn
            text, signature = thought
            parts[0]["thoughtSignature"] = signature
            parts.insert(0, {"text": text, "thought": True})
        return self._reply(parts)

    def strict_sent(self, body):
        mode = body["toolConfig"]["functionCallingConfig"]["mode"]
        return mode == "VALIDATED"  # Gemini's strict tool schema mode

    def error(self):
        message = {"code": 400, "message": "bad request", "status": "INVALID_ARGUMENT"}
        return {"error": message}


ANTHROPIC = Anthropic(
    "anthropic:claude-sonnet-4-6", "ANTHROPIC_API_KEY", "ANTHROPIC_BASE_URL", ""
)
OPENAI = OpenAI("openai:gpt-5.4-nano", "OPENAI_API_KEY", "OPENAI_BASE_URL", "/v1")
GEMINI = Gemini(
    "google-gla:gemini-3.1-flash-lite", "GEMINI_API_KEY", "GOOGLE_GEMINI_BASE_URL", ""
)
PROVIDERS = pytest.mark.parametrize(
    "provider", [ANTHROPIC, OPENAI, GEMINI], ids=["anthropic", "openai", "gemini"]
)
KEYS = ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY")


@pytest.fixture
def serve(monkeypatch):
    """Starts a fake for one provider with the scripted replies, and sets its key."""
    fakes = []
    for name in KEYS:
        monkeypatch.delenv(name, raising=False)

    def start(provider, *replies, status=200):
        fake = FakeAPI([(status, r) for r in replies])
        fakes.append(fake)
        monkeypatch.setenv(provider.base_url_env, fake.url + provider.base_path)
        monkeypatch.setenv(provider.key_env, KEY)
        return fake

    yield start
    for fake in fakes:
        fake.close()


def ask(prompt="hi", *, tools=(), settings=None, history=()):
    message = Msg(role="user", parts=[TextPart(text=prompt)])
    return ModelRequest(
        path=("llm:0",),
        messages=[*history, message.model_dump(mode="json")],
        tools=list(tools),
        settings=settings or {},
    )


def only_in_auth_header(fake, provider):
    for seen in fake.requests:
        assert provider.key_sent(seen.headers) == KEY
        assert KEY.encode() not in seen.raw and KEY not in seen.path


@PROVIDERS
async def test_a_name_reaches_its_provider_with_the_key_from_the_environment(
    serve, provider
):
    fake = serve(provider, provider.text("ready"))
    result = await PydanticAIModel(provider.model).complete(ask("Say ready"))
    [seen] = fake.requests
    assert seen.path.startswith(provider.path())
    only_in_auth_header(fake, provider)
    assert Msg.model_validate(result.message).parts == [TextPart(text="ready")]
    assert (result.usage.input, result.usage.output) == USAGE
    assert result.usage.cost_usd is not None and result.usage.cost_usd > 0
    assert result.model == provider.model
    assert KEY not in result.model_dump_json()


@PROVIDERS
async def test_a_tool_call_comes_back_and_tools_go_strict(serve, provider):
    fake = serve(provider, provider.calls(("lookup", {"metric": "signups"}, "c1")))
    result = await PydanticAIModel(provider.model).complete(
        ask("Check signups", tools=[LOOKUP])
    )
    [part] = [p for p in Msg.model_validate(result.message).parts if not _thinking(p)]
    assert isinstance(part, ToolCallPart)
    assert (part.name, part.args) == ("lookup", {"metric": "signups"})
    assert provider.strict_sent(fake.requests[0].body)


@PROVIDERS
async def test_harness_strict_off_names_the_provider_to_send_tools_non_strict(
    serve, monkeypatch, provider
):
    # ADR 0042: the provider prefix in HARNESS_STRICT_OFF turns strict off for it.
    monkeypatch.setenv("HARNESS_STRICT_OFF", provider.model.partition(":")[0])
    fake = serve(provider, provider.calls(("lookup", {"metric": "signups"}, "c1")))
    await PydanticAIModel(provider.model).complete(ask("Check", tools=[LOOKUP]))
    assert not provider.strict_sent(fake.requests[0].body)


@PROVIDERS
async def test_a_missing_key_is_a_permanent_failure_naming_its_variable(
    serve, monkeypatch, provider
):
    monkeypatch.delenv(provider.key_env, raising=False)
    port = PydanticAIModel(FunctionModel(lambda messages, info: None))
    with pytest.raises(ModelFailure, match=provider.key_env) as failure:
        await port.complete(ask(settings={"model": provider.model}))
    assert failure.value.kind == "permanent"


@PROVIDERS
async def test_a_rejected_request_is_a_permanent_failure_without_the_key(
    serve, provider
):
    serve(provider, provider.error(), status=400)
    with pytest.raises(ModelFailure) as failure:
        await PydanticAIModel(provider.model).complete(ask())
    assert failure.value.kind == "permanent"
    assert KEY not in str(failure.value)


async def test_gemini_ignores_google_api_key_for_gemini_api_key(serve, monkeypatch):
    # Pydantic AI's provider would prefer GOOGLE_API_KEY; ours reads only GEMINI_API_KEY.
    fake = serve(GEMINI, GEMINI.text("ok"))
    monkeypatch.setenv("GOOGLE_API_KEY", "another-key")
    await PydanticAIModel(GEMINI.model).complete(ask())
    assert GEMINI.key_sent(fake.requests[0].headers) == KEY


def _thinking(part):
    return isinstance(part, ThinkingPart)


def stored(result):
    """The reply as the transcript stores it: through JSON and back."""
    return json.loads(json.dumps(result.message))


async def test_gemini_thought_signatures_go_back_through_stored_messages(serve):
    signature = base64.b64encode(b"signed-thought-bytes").decode()
    fake = serve(
        GEMINI,
        GEMINI.calls(
            ("lookup", {"metric": "signups"}, "c1"),
            thought=("Look it up first.", signature),
        ),
        GEMINI.text("Signups fell."),
    )
    port = PydanticAIModel(GEMINI.model)
    question = Msg(role="user", parts=[TextPart(text="Why?")]).model_dump(mode="json")
    first = await port.complete(
        ask(tools=[LOOKUP], settings={"thinking": "low"}, history=())
    )
    reply = Msg.model_validate(stored(first))
    assert any(_thinking(p) for p in reply.parts)
    [call] = [p for p in reply.parts if isinstance(p, ToolCallPart)]
    answer = Msg(
        role="tool",
        parts=[ToolResultPart(call_id=call.id, parts=[TextPart(text="-18%")])],
    )
    await port.complete(
        ask(
            "Summarise.",
            tools=[LOOKUP],
            history=[question, stored(first), answer.model_dump(mode="json")],
        )
    )
    model_turn = next(
        c for c in fake.requests[1].body["contents"] if c["role"] == "model"
    )
    [signed] = [p for p in model_turn["parts"] if "functionCall" in p]
    assert signed["thoughtSignature"] == signature


async def test_openai_reasoning_items_go_back_through_stored_messages(serve):
    reasoning = {
        "type": "reasoning",
        "id": "rs_1",
        "summary": [],
        "encrypted_content": "encrypted-reasoning-blob",
    }
    fake = serve(
        OPENAI,
        OPENAI.calls(("lookup", {"metric": "signups"}, "c1"), reasoning=[reasoning]),
        OPENAI.text("Signups fell."),
    )
    port = PydanticAIModel(OPENAI.model)
    first = await port.complete(
        ask(tools=[LOOKUP], settings={"thinking": "low"}, history=())
    )
    reply = Msg.model_validate(stored(first))
    [thought] = [p for p in reply.parts if isinstance(p, ThinkingPart)]
    assert thought.signature == "encrypted-reasoning-blob"
    [call] = [p for p in reply.parts if isinstance(p, ToolCallPart)]
    answer = Msg(
        role="tool",
        parts=[ToolResultPart(call_id=call.id, parts=[TextPart(text="-18%")])],
    )
    question = Msg(role="user", parts=[TextPart(text="Why?")]).model_dump(mode="json")
    await port.complete(
        ask(
            "Summarise.",
            tools=[LOOKUP],
            history=[question, stored(first), answer.model_dump(mode="json")],
        )
    )
    sent = [i for i in fake.requests[1].body["input"] if i.get("type") == "reasoning"]
    assert [(i["id"], i["encrypted_content"]) for i in sent] == [
        ("rs_1", "encrypted-reasoning-blob")
    ]


def analyst(tmp_path, model, live):
    @tool
    def lookup(metric: str) -> str:
        """Look up how a metric moved last week."""
        if not live:
            raise LiveCall("lookup")
        return f"{metric}: -18% week on week, all from paid search"

    agents = tmp_path / "agents"
    agents.mkdir(exist_ok=True)
    (agents / "analyst.md").write_text(
        "---\n"
        "description: Explains metric moves\n"
        f"model: {model}\n"
        "tools: [lookup]\n"
        "---\n"
        "Use lookup, then answer in one sentence.\n"
    )
    return agents, [lookup]


@PROVIDERS
async def test_a_run_replays_with_no_live_call_and_the_key_is_never_kept(
    tmp_path, serve, provider
):
    serve(
        provider,
        provider.calls(("lookup", {"metric": "signups"}, "c1")),
        provider.calls(("final_answer", {"answer": "Paid search fell."}, "c2")),
    )
    spans = span_capture()
    agents, tools = analyst(tmp_path, provider.model, live=True)
    home = tmp_path / ".harness"
    harness = Harness.from_dir(
        agents,
        model=PydanticAIModel(provider.model, instrument=spans.provider),
        tools=tools,
        home=home,
        observers=[OpenTelemetryObserver(spans.provider, content=True)],
    )
    run = await harness.run("analyst", "Why did signups move?")
    assert isinstance(run, Finished) and run.result.status == "done"
    assert run.result.usage.cost_usd is not None and run.result.usage.cost_usd > 0

    traced = json.dumps(spans.spans())
    assert spans.spans() and "Paid search fell." in traced  # content was traced
    assert KEY not in traced
    for path in home.rglob("*"):
        if path.is_file():
            assert KEY.encode() not in path.read_bytes(), path

    agents, tools = analyst(tmp_path, provider.model, live=False)
    again = Harness.from_dir(agents, model=RaisingModel(), tools=tools, home=home)
    report = await again.replay(run.run_id)
    assert report.result == run.result
    assert report.live_calls == 0 and report.first_divergence is None
