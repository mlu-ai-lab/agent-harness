"""P6: message parts round trip (agents/messages.py, ports/model.py).

One case per part type. Each survives JSON storage unchanged and Msg -> Pydantic
AI messages -> Msg unchanged, with the thinking signature byte-identical. A v1
ToolLoopState upgrades to v2 parts.
"""

import base64

import pytest
from pydantic import TypeAdapter

from agents.messages import (
    Citation,
    DocumentPart,
    ImagePart,
    Msg,
    Part,
    TextPart,
    ThinkingPart,
    ToolCallPart,
    ToolResultPart,
)
from agents.toolloop import ToolLoopBrain, ToolLoopState
from ports.model import from_pydantic_ai, to_pydantic_ai
from tests.support import spec

pytestmark = pytest.mark.xfail(strict=True, raises=NotImplementedError, reason="#43")

# Signatures are opaque provider bytes: padding, slashes and pluses must survive.
SIGNATURE = "EqQBCkYIBxgCKkDx9+/w0Q==//signature+with/odd=chars=="
PNG = base64.b64encode(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR").decode()
PDF = base64.b64encode(b"%PDF-1.4\n1 0 obj\n%%EOF\n").decode()


def ask(text):
    return Msg(role="user", parts=[TextPart(text=text)])


CALLS = Msg(
    role="assistant",
    parts=[
        ToolCallPart(id="toolu_01", name="query_metrics", args={"by": "channel"}),
        ToolCallPart(id="toolu_02", name="chart", args={"metric": "signups"}),
    ],
)

CASES = {
    "text_with_citations": [
        Msg(role="system", parts=[TextPart(text="You are a growth analyst.")]),
        ask("Why did signups drop?"),
        Msg(
            role="assistant",
            parts=[
                TextPart(
                    text="Paid search fell 41%.",
                    citations=[
                        Citation(source_id="doc-1", quote="fell 41%", start=12, end=20),
                        Citation(source_id="doc-2"),
                    ],
                )
            ],
        ),
    ],
    "tool_call": [
        ask("Split signups by channel."),
        Msg(
            role="assistant",
            parts=[
                ToolCallPart(
                    id="toolu_01",
                    name="query_metrics",
                    args={"by": "channel", "limit": 5, "where": {"country": ["AU"]}},
                )
            ],
        ),
    ],
    "tool_result": [
        ask("Split signups by channel and chart them."),
        CALLS,
        Msg(
            role="tool",
            parts=[
                ToolResultPart(
                    call_id="toolu_01",
                    parts=[
                        TextPart(text="paid_search -41%"),
                        ImagePart(media_type="image/png", data=PNG),
                    ],
                ),
                ToolResultPart(
                    call_id="toolu_02",
                    parts=[TextPart(text="chart: unknown metric")],
                    is_error=True,
                ),
            ],
        ),
    ],
    "thinking": [
        ask("Why did signups drop?"),
        Msg(
            role="assistant",
            parts=[
                ThinkingPart(
                    text="Check the channel split first.",
                    signature=SIGNATURE,
                    provider="anthropic",
                ),
                TextPart(text="Checking the channels."),
            ],
            provider_raw={"id": "msg_01", "stop_reason": "end_turn"},
        ),
    ],
    "image": [
        Msg(
            role="user",
            parts=[
                TextPart(text="Compare these charts."),
                ImagePart(media_type="image/png", data=PNG),
                ImagePart(media_type="image/png", url="https://example.com/q3.png"),
            ],
        )
    ],
    "document": [
        Msg(
            role="user",
            parts=[
                TextPart(text="Summarise the report."),
                DocumentPart(media_type="application/pdf", data=PDF, title="Q3"),
                DocumentPart(
                    media_type="application/pdf", url="https://example.com/q4.pdf"
                ),
            ],
        )
    ],
}


@pytest.mark.parametrize("case", sorted(CASES))
def test_P6_round_trip_through_json_and_pydantic_ai(case):
    messages = CASES[case]
    stored = [Msg.model_validate_json(m.model_dump_json()) for m in messages]
    assert stored == messages
    for message in messages:
        for part in message.parts:
            again = TypeAdapter(Part).validate_python(part.model_dump(mode="json"))
            assert type(again) is type(part) and again == part
    back = from_pydantic_ai(to_pydantic_ai(messages))
    assert [m.model_dump(mode="json") for m in back] == [
        m.model_dump(mode="json") for m in messages
    ]


def test_P6_thinking_signature_is_byte_identical_in_the_provider_format():
    from pydantic_ai.messages import ModelResponse
    from pydantic_ai.messages import ThinkingPart as ProviderThinking

    provider = to_pydantic_ai(CASES["thinking"])
    [response] = [m for m in provider if isinstance(m, ModelResponse)]
    thinking = [p for p in response.parts if isinstance(p, ProviderThinking)]
    assert [(t.content, t.signature, t.provider_name) for t in thinking] == [
        ("Check the channel split first.", SIGNATURE, "anthropic")
    ]
    back = from_pydantic_ai(provider)
    part = back[-1].parts[0]
    assert isinstance(part, ThinkingPart)
    assert part.signature is not None
    assert part.signature.encode() == SIGNATURE.encode()


def test_P6_v1_tool_loop_state_upgrades_to_v2_parts():
    v1 = {
        "v": 1,
        "turn": 1,
        "catalogue": "funnel: Decompose metrics",
        "messages": [
            {"role": "user", "content": "Why did signups drop?"},
            {
                "role": "assistant",
                "content": "Looking.",
                "tool_calls": [
                    {"id": "call_0", "name": "echo", "args": {"value": "v"}}
                ],
                "provider_raw": {"id": "msg_01"},
            },
            {"role": "tool", "content": "ok", "tool_call_id": "call_0"},
            {
                "role": "assistant",
                "tool_calls": [{"id": "call_1", "name": "echo", "args": {}}],
            },
        ],
        "answer": None,
    }
    brain = ToolLoopBrain("test", "prompt", [spec()])
    upgraded = brain.upgrades[1](v1)
    assert upgraded["v"] == 2
    state = ToolLoopState.model_validate(upgraded)
    assert (state.turn, state.catalogue, state.answer) == (1, v1["catalogue"], None)
    expected = [
        ask("Why did signups drop?"),
        Msg(
            role="assistant",
            parts=[
                TextPart(text="Looking."),
                ToolCallPart(id="call_0", name="echo", args={"value": "v"}),
            ],
            provider_raw={"id": "msg_01"},
        ),
        Msg(
            role="tool",
            parts=[ToolResultPart(call_id="call_0", parts=[TextPart(text="ok")])],
        ),
        Msg(
            role="assistant",
            parts=[ToolCallPart(id="call_1", name="echo", args={})],
        ),
    ]
    assert [m.model_dump(mode="json") for m in state.messages] == [
        m.model_dump(mode="json") for m in expected
    ]
