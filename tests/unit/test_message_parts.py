"""Ticket #43: message parts, beyond P6's round trips.

Invalid parts are rejected, a real provider response keeps what the provider
needs back (part ids, details, response id), a tool result knows its tool's name,
and a run saved on the M0 `Msg` still upgrades and resumes.
"""

import base64

import pytest
from pydantic import BaseModel, ValidationError
from pydantic_ai.messages import Citation as ProviderCitation
from pydantic_ai.messages import (
    DocumentCitationSource,
    ModelRequest,
    ModelResponse,
    SystemPromptPart,
    ToolReturnPart,
    UserPromptPart,
    WebCitationSource,
)
from pydantic_ai.messages import TextPart as ProviderText
from pydantic_ai.messages import ThinkingPart as ProviderThinking
from pydantic_ai.messages import ToolCallPart as ProviderToolCall

from agents.harness import Harness
from agents.messages import (
    Citation,
    DocumentPart,
    ImagePart,
    Msg,
    TextPart,
    ThinkingPart,
    ToolCallPart,
    ToolResultPart,
)
from agents.toolloop import ToolLoopBrain, ToolLoopState
from agents.tools import tool
from kernel.brain import Pins
from kernel.ports import Finished, ModelResult, Paused, ToolContext
from ports.jsonschema import JsonSchemaValidator
from ports.model import from_pydantic_ai, to_pydantic_ai
from tests.harness import host
from tests.support import ScriptedModel, Tools, response, spec

PNG = base64.b64encode(b"\x89PNG\r\n\x1a\n").decode()


def text(role, value):
    return Msg(role=role, parts=[TextPart(text=value)])


# Invalid parts are rejected --------------------------------------------------


@pytest.mark.parametrize(
    "fields",
    [
        {"media_type": "image/png"},  # neither
        {"media_type": "image/png", "data": PNG, "url": "https://x/a.png"},  # both
        {"media_type": "image/png", "data": "not base64!"},
        {"media_type": "image/png", "data": PNG.rstrip("=")},  # not canonical
        {"media_type": "application/pdf", "data": PNG},  # not an image
    ],
)
def test_an_image_needs_exactly_one_canonical_source_and_an_image_type(fields):
    with pytest.raises(ValidationError):
        ImagePart(**fields)


def test_a_document_needs_exactly_one_source_and_is_not_an_image():
    with pytest.raises(ValidationError):
        DocumentPart(media_type="application/pdf")
    with pytest.raises(ValidationError):
        DocumentPart(media_type="image/png", url="https://x/a.png")
    with pytest.raises(ValidationError):
        DocumentPart(media_type="", url="https://x/a")
    assert DocumentPart(media_type="text/plain", url="https://x/a.txt").url


def test_a_citation_anchor_is_a_whole_range():
    with pytest.raises(ValidationError):
        Citation(source_id="doc-1", start=3)
    with pytest.raises(ValidationError):
        Citation(source_id="doc-1", start=5, end=5)
    with pytest.raises(ValidationError):
        Citation(source_id="")


@pytest.mark.parametrize(
    ("role", "part"),
    [
        ("system", ImagePart(media_type="image/png", data=PNG)),
        ("user", ToolCallPart(id="c", name="t", args={})),
        ("user", ToolResultPart(call_id="c", parts=[])),
        ("user", ThinkingPart(text="hm")),
        ("assistant", ToolResultPart(call_id="c", parts=[])),
        ("assistant", ImagePart(media_type="image/png", data=PNG)),
        ("tool", TextPart(text="ok")),
        ("user", TextPart(text="x", citations=[Citation(source_id="d")])),
        (
            "tool",
            ToolResultPart(
                call_id="c",
                parts=[TextPart(text="x", citations=[Citation(source_id="d")])],
            ),
        ),
    ],
)
def test_a_part_goes_only_where_the_provider_format_can_carry_it(role, part):
    with pytest.raises(ValidationError):
        Msg(role=role, parts=[part])


def test_only_an_assistant_message_may_be_empty():
    assert Msg(role="assistant", parts=[]).parts == []
    for role in ("system", "user", "tool"):
        with pytest.raises(ValidationError):
            Msg(role=role, parts=[])


# A real provider response ----------------------------------------------------


REDACTED = ProviderThinking(
    "", id="redacted_thinking", signature="opaque==", provider_name="anthropic"
)
PROVIDER = ModelResponse(
    parts=[
        REDACTED,
        ProviderText(
            "Paid search fell.",
            citations=[
                ProviderCitation(
                    sources=[
                        WebCitationSource("https://x/report", excerpts=["fell 41%"]),
                        DocumentCitationSource(document_id="file_1"),
                    ]
                )
            ],
        ),
        ProviderToolCall(
            "query",
            '{"by": "channel"}',
            tool_call_id="call_1",
            id="fc_1",
            provider_name="openai",
            provider_details={"status": "completed"},
        ),
    ],
    model_name="claude-sonnet-5-5",
    provider_name="anthropic",
    provider_response_id="msg_01",
    finish_reason="tool_call",
    provider_details={"stop_reason": "tool_use"},
)


def test_a_provider_response_becomes_parts_and_provider_raw():
    [message] = from_pydantic_ai([PROVIDER])
    assert message.role == "assistant"
    assert message.parts == [
        ThinkingPart(text="", signature="opaque==", provider="anthropic"),
        TextPart(
            text="Paid search fell.",
            citations=[
                Citation(source_id="https://x/report", quote="fell 41%"),
                Citation(source_id="file_1"),
            ],
        ),
        ToolCallPart(id="call_1", name="query", args={"by": "channel"}),
    ]
    assert message.provider_raw == {
        "model_name": "claude-sonnet-5-5",
        "provider_name": "anthropic",
        "provider_response_id": "msg_01",
        "finish_reason": "tool_call",
        "provider_details": {"stop_reason": "tool_use"},
        "parts": [
            {"kind": "thinking", "id": "redacted_thinking"},
            {},
            {
                "kind": "tool-call",
                "id": "fc_1",
                "provider_name": "openai",
                "provider_details": {"status": "completed"},
            },
        ],
    }
    Msg.model_validate_json(message.model_dump_json())  # it is JSON


def test_a_stored_response_goes_back_with_what_the_provider_sent():
    [message] = from_pydantic_ai([PROVIDER])
    stored = Msg.model_validate_json(message.model_dump_json())
    [again] = to_pydantic_ai([stored])
    assert isinstance(again, ModelResponse)
    thinking, _, call = again.parts
    assert isinstance(thinking, ProviderThinking)
    assert (thinking.id, thinking.signature, thinking.provider_name) == (
        "redacted_thinking",
        "opaque==",
        "anthropic",
    )
    assert isinstance(call, ProviderToolCall)
    assert (call.id, call.provider_name, call.provider_details) == (
        "fc_1",
        "openai",
        {"status": "completed"},
    )
    assert (again.provider_name, again.provider_response_id, again.model_name) == (
        "anthropic",
        "msg_01",
        "claude-sonnet-5-5",
    )
    assert from_pydantic_ai([again]) == [stored]


def test_edited_parts_drop_the_per_part_provider_fields():
    [message] = from_pydantic_ai([PROVIDER])
    edited = message.model_copy(update={"parts": message.parts[1:]})
    [again] = to_pydantic_ai([edited])
    assert isinstance(again, ModelResponse)
    assert [getattr(p, "id", None) for p in again.parts] == [None, None]


THOUGHT = ThinkingPart(text="t", signature="s", provider="anthropic")


@pytest.mark.parametrize(
    "raw",
    [
        {"parts": [{"kind": "text", "id": "t1"}, {}]},  # another part's fields
        {"parts": [{"kind": "thinking", "id": 7, "provider_name": "openai"}, {}]},
        {"finish_reason": "done", "model_name": ["x"], "provider_details": "x"},
    ],
)
def test_provider_raw_that_does_not_fit_stays_out_of_the_provider_fields(raw):
    message = Msg(
        role="assistant", parts=[THOUGHT, TextPart(text="hi")], provider_raw=raw
    )
    [again] = to_pydantic_ai([message])
    assert isinstance(again, ModelResponse)
    thinking = again.parts[0]
    assert isinstance(thinking, ProviderThinking)
    assert (thinking.id, thinking.provider_name) == (None, "anthropic")
    assert (again.finish_reason, again.model_name, again.provider_details) == (
        None,
        None,
        None,
    )
    assert from_pydantic_ai([again]) == [message]


def test_a_web_citation_goes_out_as_a_web_source():
    cited = TextPart(
        text="Fell.", citations=[Citation(source_id="https://x/r", quote="fell")]
    )
    message = Msg(role="assistant", parts=[cited])
    [again] = to_pydantic_ai([message])
    assert isinstance(again, ModelResponse)
    assert isinstance(again.parts[0], ProviderText)
    [citation] = again.parts[0].citations or []
    [source] = citation.sources
    assert isinstance(source, WebCitationSource) and source.url == "https://x/r"
    assert from_pydantic_ai([again]) == [message]


def test_unknown_provider_parts_fail_loudly():
    from pydantic_ai.messages import NativeToolCallPart

    with pytest.raises(ValueError, match="builtin-tool-call"):
        from_pydantic_ai(
            [ModelResponse(parts=[NativeToolCallPart("web_search", {"q": "x"})])]
        )


def test_a_user_message_is_one_user_prompt():
    message = Msg(
        role="user",
        parts=[TextPart(text="Compare."), ImagePart(media_type="image/png", data=PNG)],
    )
    [request] = to_pydantic_ai([message])
    assert isinstance(request, ModelRequest)
    [prompt] = request.parts
    assert isinstance(prompt, UserPromptPart) and len(prompt.content) == 2
    assert from_pydantic_ai([request]) == [message]


def test_a_mixed_pydantic_ai_request_splits_by_role():
    request = ModelRequest(
        parts=[SystemPromptPart("Be brief."), UserPromptPart("Why?")]
    )
    assert from_pydantic_ai([request]) == [
        text("system", "Be brief."),
        text("user", "Why?"),
    ]


# Tool results ----------------------------------------------------------------


def calls(*names):
    parts = [ToolCallPart(id=f"c{i}", name=n, args={}) for i, n in enumerate(names)]
    return Msg(role="assistant", parts=parts)


def test_a_tool_result_takes_its_calls_name_and_error_outcome():
    result = Msg(
        role="tool",
        parts=[
            ToolResultPart(call_id="c0", parts=[TextPart(text="ok")]),
            ToolResultPart(call_id="c1", parts=[TextPart(text="boom")], is_error=True),
        ],
    )
    *_, request = to_pydantic_ai([text("user", "go"), calls("echo", "fail"), result])
    assert isinstance(request, ModelRequest)
    returns = [p for p in request.parts if isinstance(p, ToolReturnPart)]
    assert [(r.tool_name, r.tool_call_id, r.content, r.outcome) for r in returns] == [
        ("echo", "c0", "ok", "success"),
        ("fail", "c1", "boom", "failed"),
    ]


def test_a_tool_result_without_its_call_raises():
    orphan = Msg(role="tool", parts=[ToolResultPart(call_id="c9", parts=[])])
    with pytest.raises(ValueError, match="c9"):
        to_pydantic_ai([text("user", "go"), orphan])


# The v1 -> v2 upgrade --------------------------------------------------------


def test_upgrade_keeps_empty_user_text_and_the_brains_prompt():
    brain = ToolLoopBrain("test", "Be brief.", [spec()])
    v1 = {
        "v": 1,
        "turn": 1,
        "catalogue": "",
        "messages": [
            {"role": "user", "content": ""},
            {"role": "assistant", "content": ""},
            {"role": "tool", "content": "", "tool_call_id": "call_0"},
        ],
        "answer": "",
    }
    state = ToolLoopState.model_validate(brain.upgrades[1](v1))
    assert (state.v, state.prompt, state.answer) == (2, "Be brief.", "")
    assert state.messages == [
        text("user", ""),
        Msg(role="assistant", parts=[]),
        Msg(
            role="tool",
            parts=[ToolResultPart(call_id="call_0", parts=[TextPart(text="")])],
        ),
    ]


def test_start_stores_the_prompt_and_the_model_sees_it():
    brain = ToolLoopBrain("test", "Be brief.", [spec()])
    state = brain.start("find it", Pins())
    assert (state.v, state.prompt) == (2, "Be brief.")
    brain.prompt = "Changed."  # a new deploy; this run keeps its own prompt
    [llm] = brain.decide(state)
    system = Msg.model_validate(llm.messages[0])
    assert system == text("system", "Be brief.")


SENT: list[str] = []


@tool(risk="write", approval=True)
def send(to: str, ctx: ToolContext) -> str:
    """Send a message."""
    SENT.append(to)
    return f"sent to {to}"


def v1_response(content="", calls=()):
    """A model step result as M0 stored it: the v1 Msg shape."""
    message = {
        "role": "assistant",
        "content": content,
        "tool_calls": [{"id": i, "name": n, "args": a} for i, n, a in calls],
        "tool_call_id": None,
        "provider_raw": None,
    }
    return ModelResult(message=message, finish_reason="tool_use")


async def test_a_run_paused_on_the_m0_msg_resumes(tmp_path):
    SENT.clear()
    mailer = tmp_path / "mailer.md"
    mailer.write_text("---\ndescription: Mails\ntools: [send]\n---\nYou mail.\n")

    def build(script):
        model = ScriptedModel(script)
        harness = Harness(
            [mailer], model=model, tools=[send], runtime="langgraph", home=tmp_path
        )
        return harness, model

    m0, _ = build({("llm:0",): v1_response("Sending.", [("s", "send", {"to": "mi"})])})
    paused = await m0.run("mailer", "mail mi")
    assert isinstance(paused, Paused) and SENT == []

    # The new code resumes it: llm:0 replays from the checkpoint, never re-asked.
    now, model = build({("llm:1",): response("done")})
    answers = {r.approval_id: Harness.approve(r, "mi") for r in paused.requests}
    finished = await now.resume(paused, answers)
    assert isinstance(finished, Finished) and finished.result.answer == "done"
    assert SENT == ["mi"]
    [request] = model.requests
    sent = [Msg.model_validate(m) for m in request.messages]
    assert [m.role for m in sent] == ["system", "user", "assistant", "tool"]
    assert sent[2].parts == [
        TextPart(text="Sending."),
        ToolCallPart(id="s", name="send", args={"to": "mi"}),
    ]
    assert sent[3].parts == [
        ToolResultPart(call_id="s", parts=[TextPart(text="sent to mi")])
    ]


async def test_a_v1_state_runs_through_the_kernels_upgrade(tmp_path):
    class V1(BaseModel):  # what an M0 ToolLoopState looked like
        v: int
        turn: int
        messages: list[dict]

    class FromCheckpoint(ToolLoopBrain):
        def start(self, task, pins):
            return V1(
                v=1,
                turn=1,
                messages=[
                    {"role": "user", "content": "task"},
                    {
                        "role": "assistant",
                        "tool_calls": [{"id": "c", "name": "echo", "args": {}}],
                    },
                ],
            )

    model = ScriptedModel({("llm:1",): response("done")})
    tools = Tools("from tool")
    brain = FromCheckpoint("test", "prompt", [spec()])
    finished = await host(
        tmp_path, [brain], model=model, tools=tools, validator=JsonSchemaValidator()
    ).start("t", "test", "unused")
    assert isinstance(finished, Finished) and finished.result.answer == "done"
    assert [context.scope.path for _, context in tools.calls] == [("tool:0.0",)]
    [request] = model.requests
    sent = [Msg.model_validate(m) for m in request.messages]
    assert sent[0] == text("system", "prompt")
    assert sent[-1] == Msg(
        role="tool",
        parts=[ToolResultPart(call_id="c", parts=[TextPart(text="from tool")])],
    )
