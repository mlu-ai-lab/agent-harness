"""P3 (M1b): the MCP client against `fake_mcp_server`, on stdio and streamable HTTP.

`MCPTools` is driven through the kernel's `ToolStep` with the ledger, as a run
drives it, so each case observes the `EffectResult` a brain would see. A tool's
result is a list of message parts as JSON, the same value an `@tool` returning
those parts gives (ADR 0053).
"""

import base64
import json
from pathlib import Path

import pytest

from agents.messages import DocumentPart, ImagePart, TextPart
from agents.tools import FunctionTools, tool
from contract.ledger import LedgerExtension
from contract.sqlite import SQLiteLedgerStore
from kernel.context import RunContext
from kernel.effects import CallTool, ToolCall, ToolSpec
from kernel.ids import RunScope
from kernel.steps import ToolStep
from ports.mcp import MCPToolConfig, MCPTools
from tests.support import mcp_tool, stub_xfail

PINNED = Path(__file__).with_name("mcp_specs")
TRANSPORTS = ["stdio", "streamable_http"]
PNG = base64.b64encode(b"\x89PNG fake image").decode()
REPORT = "# Report\nSignups fell 18%."

TOOLS = [
    mcp_tool(
        "lookup",
        description="Look up a metric",
        properties={"metric": {"type": "string"}},
        annotations={"readOnlyHint": True, "idempotentHint": True},
    ),
    mcp_tool(
        "send",
        description="Send a message",
        properties={"to": {"type": "string"}, "body": {"type": "string"}},
        annotations={"destructiveHint": True},
    ),
    mcp_tool(
        "pay",
        description="Pay an invoice",
        properties={"invoice": {"type": "string"}, "amount": {"type": "number"}},
    ),
]
CONFIG = {
    "lookup": MCPToolConfig(risk="read"),
    "pay": MCPToolConfig(risk="irreversible", idempotent=True, approval=True),
}


def pinned(name):
    return json.loads((PINNED / f"{name}.json").read_text())


def scope(effect_id="tool:0.0"):
    return RunScope(thread_id="t", run_id="r", path=(effect_id,))


async def step(tmp_path, port, spec, args, effect_id="tool:0.0"):
    """One tool call through ToolStep with the ledger: the EffectResult a run gets."""
    ledger = LedgerExtension(SQLiteLedgerStore(tmp_path / "ledger.sqlite"))
    effect = CallTool(
        effect_id=effect_id, call=ToolCall(id="call_0", name=spec.name, args=args)
    )
    return await ToolStep(port, [ledger]).run(effect, scope(effect_id), spec, 1)


async def pin(fake_mcp_server, fake_credentials, transport, **fields):
    server = fake_mcp_server.server(transport, **fields)
    tools = MCPTools([server], fake_credentials)
    return tools, {s.name: s for s in await tools.pin("fake", RunContext())}


@stub_xfail("#102")
@pytest.mark.parametrize("transport", TRANSPORTS)
async def test_P3_tool_specs_equal_the_pinned_files(
    fake_mcp_server, fake_credentials, transport
):
    fake_mcp_server.set_tools(TOOLS)
    _, bare = await pin(fake_mcp_server, fake_credentials, transport)
    assert [s.model_dump(mode="json") for s in bare.values()] == pinned("unconfigured")
    _, configured = await pin(
        fake_mcp_server, fake_credentials, transport, tools=CONFIG
    )
    assert [s.model_dump(mode="json") for s in configured.values()] == pinned(
        "configured"
    )


@stub_xfail("#102")
@pytest.mark.parametrize("transport", TRANSPORTS)
async def test_P3_content_gives_the_parts_an_equivalent_tool_gives(
    tmp_path, fake_mcp_server, fake_credentials, transport
):
    content = [
        {"type": "text", "text": "Signups fell 18%."},
        {"type": "image", "data": PNG, "mimeType": "image/png"},
        {
            "type": "resource",
            "resource": {
                "uri": "file:///report.md",
                "mimeType": "text/markdown",
                "text": REPORT,
            },
        },
    ]
    fake_mcp_server.set_tools([mcp_tool("report", content=content)])
    tools, specs = await pin(
        fake_mcp_server,
        fake_credentials,
        transport,
        tools={"report": MCPToolConfig(risk="read")},
    )

    @tool(name="report")
    def report(value: str) -> list:
        """The same answer as a function."""
        return [
            TextPart(text="Signups fell 18%.").model_dump(mode="json"),
            ImagePart(media_type="image/png", data=PNG).model_dump(mode="json"),
            DocumentPart(
                media_type="text/markdown",
                data=base64.b64encode(REPORT.encode()).decode(),
                title="file:///report.md",
            ).model_dump(mode="json"),
        ]

    spec = specs["report"]
    from_mcp = await step(tmp_path, tools, spec, {"value": "x"})
    from_function = await step(
        tmp_path, FunctionTools([report]), spec, {"value": "x"}, "tool:1.0"
    )
    assert from_mcp.status == "ok"
    assert from_mcp.value == from_function.value
    assert len(fake_mcp_server.calls("report")) == 1


@stub_xfail("#102")
@pytest.mark.parametrize("transport", TRANSPORTS)
async def test_P3_failures_map_to_error_kinds(
    tmp_path, fake_mcp_server, fake_credentials, transport
):
    fake_mcp_server.set_tools(
        [
            mcp_tool(
                "refuse", error="is_error", content=[{"type": "text", "text": "no"}]
            ),
            mcp_tool("send", error="crash"),
            mcp_tool("later"),
        ]
    )
    tools, specs = await pin(fake_mcp_server, fake_credentials, transport)
    refused = await step(tmp_path, tools, specs["refuse"], {"value": "a"})
    assert refused.error_kind == "permanent" and "no" in (refused.error or "")
    # The request arrived and the server died before answering: a write may have
    # happened, so the outcome is unknown and the ledger keeps the call started.
    crashed = await step(tmp_path, tools, specs["send"], {"value": "b"}, "tool:1.0")
    assert crashed.error_kind == "unknown_outcome"
    assert len(fake_mcp_server.calls("send")) == 1
    # Down before the request is sent: nothing happened, so retryable.
    fake_mcp_server.down()
    unsent = await step(tmp_path, tools, specs["later"], {"value": "c"}, "tool:2.0")
    assert unsent.error_kind == "retryable"
    assert fake_mcp_server.calls("later") == []


def test_P3_pinned_files_name_every_tool_once():
    for name in ("unconfigured", "configured"):
        specs = [ToolSpec.model_validate(s) for s in pinned(name)]
        assert [s.name for s in specs] == [t["name"] for t in TOOLS]
        assert all(
            s.input_schema == t["input_schema"]
            for s, t in zip(specs, TOOLS, strict=True)
        )
