"""U43 and U44 (M1b): MCP tools through the Harness (P3, C1, C2, C3, K6, K7, K9,
invariant 12, ADR 0048).

Agents name servers in their frontmatter (`mcp: [fake]`); the Harness gets the
servers as `MCPServer`s. `explain()["mcp"][server]["tools"][tool]` shows each
tool's configured `risk`, `idempotent` and `approval` next to the server's
`annotations` (ADR 0053).
"""

import pytest

from agents.harness import Harness
from agents.toolloop import ToolLoopBrain
from agents.tools import tool
from kernel.agent import FailClosed, make_agent
from kernel.context import CredentialsHandle, RunContext
from kernel.ports import Finished, Paused
from kernel.version import schema_hash
from ports.mcp import MCPToolConfig
from tests.support import ScriptedModel, final, mcp_tool, response, stub_xfail, text

TASK = "Why did signups drop?"
TRANSPORTS = ["stdio", "streamable_http"]


def lead(folder, *, servers=("fake",), tools=()):
    folder.mkdir(parents=True, exist_ok=True)
    listed = ", ".join(servers)
    named = f"tools: [{', '.join(tools)}]\n" if tools else ""
    (folder / "lead.md").write_text(
        f"---\ndescription: Uses MCP\nmcp: [{listed}]\n{named}---\nYou investigate.\n"
    )
    return folder


def harness(tmp_path, model, servers, **options):
    return Harness.from_dir(
        lead(tmp_path / "agents", servers=[s.name for s in servers]),
        model=model,
        runtime="langgraph",
        home=tmp_path / "home",
        mcp=servers,
        **options,
    )


def tool_results(request):
    """The tool results the model was sent in one request, as (text, is_error)."""
    return [
        (text({"role": "tool", "parts": [part]}), part["is_error"])
        for message in request.messages
        if message["role"] == "tool"
        for part in message["parts"]
    ]


@stub_xfail("#102")
@pytest.mark.parametrize("transport", TRANSPORTS)
async def test_U43_unconfigured_mcp_tools_are_non_idempotent_writes(
    tmp_path, fake_mcp_server, transport
):
    fake_mcp_server.set_tools(
        [
            mcp_tool(
                "lookup", annotations={"readOnlyHint": True, "idempotentHint": True}
            ),
            mcp_tool("send", error="crash"),
        ]
    )
    model = ScriptedModel(
        {
            ("llm:0",): response(calls=[("call_0", "send", {"value": "hi"})]),
            ("llm:1",): final("done"),
        }
    )
    h = harness(tmp_path, model, [fake_mcp_server.server(transport)])
    shown = h.explain()["mcp"]["fake"]["tools"]
    # Annotations are shown next to the configured risk and change nothing.
    assert shown["lookup"] == {
        "risk": "write",
        "idempotent": False,
        "approval": False,
        "annotations": {"readOnlyHint": True, "idempotentHint": True},
    }
    assert shown["send"]["risk"] == "write" and shown["send"]["idempotent"] is False

    status = await h.run("lead", TASK)
    assert isinstance(status, Finished) and status.result.status == "done"
    specs = {t.name: t for t in model.requests[0].tools}
    assert specs["lookup"].risk == "write" and specs["lookup"].idempotent is False
    # The server died after the request arrived: unknown, never sent twice.
    [(result, is_error)] = tool_results(model.requests[1])
    assert is_error and result.startswith("Error (unknown_outcome)")
    assert len(fake_mcp_server.calls("send")) == 1


@stub_xfail("#102")
def test_U43_an_agent_naming_a_server_fails_closed_without_the_ledger():
    brain = ToolLoopBrain("lead", "You investigate.", [], mcp=["fake"])
    with pytest.raises(FailClosed):
        make_agent(brain)


@stub_xfail("#102")
@pytest.mark.parametrize("transport", TRANSPORTS)
async def test_U43_per_tool_config_sets_the_spec_and_approval_pauses(
    tmp_path, fake_mcp_server, transport
):
    fake_mcp_server.set_tools(
        [mcp_tool("lookup"), mcp_tool("pay"), mcp_tool("tag"), mcp_tool("publish")]
    )
    config = {
        "lookup": MCPToolConfig(risk="read"),
        "pay": MCPToolConfig(risk="irreversible"),
        "tag": MCPToolConfig(idempotent=True),
        "publish": MCPToolConfig(approval=True),
    }
    model = ScriptedModel(
        {
            ("llm:0",): response(calls=[("call_0", "publish", {"value": "report"})]),
            ("llm:1",): final("published"),
        }
    )
    h = harness(tmp_path, model, [fake_mcp_server.server(transport, tools=config)])
    shown = h.explain()["mcp"]["fake"]["tools"]
    assert {
        name: (t["risk"], t["idempotent"], t["approval"]) for name, t in shown.items()
    } == {
        "lookup": ("read", False, False),
        "pay": ("irreversible", False, False),
        "tag": ("write", True, False),
        "publish": ("write", False, True),
    }
    paused = await h.run("lead", TASK)
    assert isinstance(paused, Paused)
    [request] = paused.requests
    assert request.tool == "publish"
    assert fake_mcp_server.calls("publish") == []
    specs = {t.name: t for t in model.requests[0].tools}
    assert (specs["lookup"].risk, specs["pay"].risk) == ("read", "irreversible")
    assert specs["tag"].idempotent and specs["publish"].requires_approval
    done = await h.resume(paused, {request.approval_id: Harness.approve(request, "Mi")})
    assert isinstance(done, Finished) and done.result.status == "done"
    assert len(fake_mcp_server.calls("publish")) == 1


@tool
def lookup(value: str) -> str:
    """A local tool named like the server's."""
    return value


@stub_xfail("#102")
@pytest.mark.parametrize("clash", ["across_servers", "with_a_tool"])
def test_U43_a_tool_name_clash_fails_at_build(tmp_path, fake_mcp_server, clash):
    fake_mcp_server.set_tools([mcp_tool("lookup")])
    first = fake_mcp_server.stdio("first")
    if clash == "across_servers":
        servers, tools = [first, fake_mcp_server.stdio("second")], []
    else:
        servers, tools = [first], [lookup]
    folder = lead(
        tmp_path / "agents",
        servers=[s.name for s in servers],
        tools=[t.name for t in tools],
    )
    with pytest.raises((ValueError, FailClosed), match="lookup"):
        Harness.from_dir(
            folder,
            model=ScriptedModel({}),
            tools=tools,
            runtime="langgraph",
            home=tmp_path / "home",
            mcp=servers,
        )


@stub_xfail("#102")
@pytest.mark.parametrize("transport", TRANSPORTS)
async def test_U44_a_run_keeps_the_tools_it_pinned_and_its_own_secrets(
    tmp_path, fake_mcp_server, fake_credentials, transport
):
    old = {"value": {"type": "string"}}
    new = {"q": {"type": "integer"}}
    fake_mcp_server.set_tools([mcp_tool("lookup", properties=old), mcp_tool("publish")])
    fake_mcp_server.log_credentials("X-Token")
    server = fake_mcp_server.server(
        transport,
        credentials={"X-Token": "token"},
        tools={"publish": MCPToolConfig(approval=True)},
    )
    model = ScriptedModel(
        {
            ("llm:0",): response(
                calls=[
                    ("call_0", "lookup", {"value": "signups"}),
                    ("call_1", "publish", {"value": "draft"}),
                ]
            ),
            # After the resume: the tool added mid-run, and lookup as pinned.
            ("llm:1",): response(
                calls=[
                    ("call_0", "added", {"value": "x"}),
                    ("call_1", "lookup", {"value": "again"}),
                ]
            ),
            ("llm:2",): final("done"),
        }
    )
    alice = RunContext(user_id="a", credentials=CredentialsHandle(ref="user:a"))
    bob = RunContext(user_id="b", credentials=CredentialsHandle(ref="user:b"))

    def build():
        return harness(tmp_path, model, [server], credentials=fake_credentials)

    paused = await build().run("lead", TASK, thread="t1", context=alice)
    assert isinstance(paused, Paused)
    # Mid-run, while the run is paused: a new tool, a changed schema, and
    # tools/list_changed to every listening client.
    fake_mcp_server.add_tool(mcp_tool("added"))
    fake_mcp_server.change_schema("lookup", new)
    [request] = paused.requests
    resumed = build()
    done = await resumed.resume(
        paused, {request.approval_id: Harness.approve(request, "Mi")}
    )
    assert isinstance(done, Finished) and done.result.status == "done"
    for sent in model.requests[1:3]:  # the model never sees the new list
        listed = {t.name: t for t in sent.tools}
        assert "added" not in listed
        assert listed["lookup"].input_schema["properties"] == old
    added, again = tool_results(model.requests[2])
    assert added[1] and added[0].startswith("Error (invalid_args)")
    assert not again[1]
    assert fake_mcp_server.calls("added") == []
    [stamp] = (await resumed.host.stamps("t1"))[()]
    assert stamp.tool_schemas["lookup"] == schema_hash(
        mcp_tool("lookup", properties=old)["input_schema"]
    )

    # The next run pins again: the new tool and schema, and Bob's secret.
    model.script[("llm:0",)] = final("nothing to do")
    await build().run("lead", TASK, thread="t2", context=bob)
    listed = {t.name: t for t in model.requests[-1].tools}
    assert "added" in listed and listed["lookup"].input_schema["properties"] == new
    [stamp] = (await resumed.host.stamps("t2"))[()]
    assert stamp.tool_schemas["lookup"] == schema_hash(
        mcp_tool("lookup", properties=new)["input_schema"]
    )
    # Every call carried the secret resolved for its own run's handle.
    tokens = [c["credentials"]["X-Token"] for c in fake_mcp_server.calls()]
    assert tokens == [fake_credentials.sentinel("token", "user:a")] * 3
    assert ("user:b", "token") in fake_credentials.lookups
