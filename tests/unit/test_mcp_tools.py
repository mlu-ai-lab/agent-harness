"""MCP tools (#102, P3): the port's own edges, beyond tests/contract/test_mcp.py.

Content mapping for the blocks P3 doesn't pin, credentials per run, routing by
the pinned server, and what the kernel and the Harness do with pinned MCP specs.
"""

import base64
import json

import pytest

from agents.harness import Harness
from agents.toolloop import ToolLoopBrain
from agents.tools import tool
from contract.ledger import LedgerExtension
from contract.permissions import PermissionsExtension
from contract.sqlite import SQLiteLedgerStore
from contract.version import stamp
from kernel.agent import FailClosed, build_registry, make_agent
from kernel.brain import Pins
from kernel.context import CredentialMissing, CredentialsHandle, RunContext
from kernel.effects import CallTool, ToolCall, ToolSpec
from kernel.ids import RunScope
from kernel.pipeline import Allow, Block, CheckContext
from kernel.ports import ToolContext
from ports.mcp import MCPServer, MCPToolConfig, MCPTools
from tests.support import FakeCredentials, ScriptedModel, Tools, final, mcp_tool


def context_for(spec, run_context=None):
    scope = RunScope(thread_id="t", run_id="r", path=("tool:0.0",))
    return ToolContext(
        scope=scope,
        idempotency_key="k",
        attempt=1,
        spec=spec,
        run_context=run_context or RunContext(),
    )


async def test_audio_blob_and_link_content_become_parts(fake_mcp_server):
    blob = base64.b64encode(b"%PDF").decode()
    content = [
        {"type": "audio", "data": "QUJD", "mimeType": "audio/wav"},
        {
            "type": "resource",
            "resource": {
                "uri": "file:///a.pdf",
                "mimeType": "application/pdf",
                "blob": blob,
            },
        },
        {"type": "resource_link", "uri": "https://x.test/r", "name": "r"},
    ]
    fake_mcp_server.set_tools([mcp_tool("fetch", content=content)])
    tools = MCPTools([fake_mcp_server.stdio()], FakeCredentials())
    [spec] = await tools.pin("fake", RunContext())
    value = await tools.run(
        ToolCall(id="c", name="fetch", args={"value": "x"}), context_for(spec)
    )
    assert value == [
        {
            "type": "document",
            "media_type": "audio/wav",
            "data": "QUJD",
            "url": None,
            "title": None,
        },
        {
            "type": "document",
            "media_type": "application/pdf",
            "data": blob,
            "url": None,
            "title": "file:///a.pdf",
        },
        # A link stays inert text: nothing fetches it for the model.
        {"type": "text", "text": "https://x.test/r", "citations": []},
    ]


async def test_each_call_takes_the_secret_of_its_own_run(fake_mcp_server):
    fake_mcp_server.log_credentials("X-Token")
    credentials = FakeCredentials()
    server = fake_mcp_server.stdio(credentials={"X-Token": "token"})
    tools = MCPTools([server], credentials)
    alice = RunContext(credentials=CredentialsHandle(ref="user:a"))
    [spec] = await tools.pin("fake", alice)
    call = ToolCall(id="c", name="lookup", args={"value": "x"})
    await tools.run(call, context_for(spec, alice))
    await tools.run(
        call, context_for(spec, RunContext(credentials=CredentialsHandle(ref="user:b")))
    )
    tokens = [c["credentials"]["X-Token"] for c in fake_mcp_server.calls()]
    assert tokens == [
        FakeCredentials.sentinel("token", "user:a"),
        FakeCredentials.sentinel("token", "user:b"),
    ]


async def test_a_missing_secret_names_the_handle_and_never_connects(fake_mcp_server):
    from kernel.context import CredentialMissing

    server = fake_mcp_server.stdio(credentials={"X-Token": "absent"})
    tools = MCPTools([server], FakeCredentials(missing={"absent"}))
    spec = ToolSpec(name="lookup", description="", input_schema={}, risk="write")
    ctx = context_for(spec, RunContext(credentials=CredentialsHandle(ref="user:a")))
    with pytest.raises(CredentialMissing, match=r"'absent'.*'user:a'"):
        await tools.run(ToolCall(id="c", name="lookup", args={"value": "x"}), ctx)
    assert fake_mcp_server.calls() == []


def test_server_names_are_unique():
    server = MCPServer(name="a", transport="stdio", command=["x"])
    with pytest.raises(ValueError, match="'a'"):
        MCPTools([server, server], FakeCredentials())


def writes(*names, **options):
    return [
        ToolSpec(name=n, description="", input_schema={}, risk="write", **options)
        for n in names
    ]


def test_the_stamp_holds_the_pinned_schemas_of_the_agents_servers_only():
    brain = ToolLoopBrain("lead", "p", [], mcp=["fake"])
    agent = make_agent(
        brain, extensions=[LedgerExtension(SQLiteLedgerStore(":memory:"))]
    )
    pins = Pins(mcp={"fake": writes("lookup"), "other": writes("unused")})
    stamped = stamp(agent, pins)
    assert set(stamped.tool_schemas) == {"lookup"}
    assert stamped.tool_policies is not None
    assert stamped.tool_policies["lookup"].risk == "write"


def test_permissions_allow_the_tools_of_the_agents_servers():
    allow = PermissionsExtension([], servers=["fake"])
    effect = CallTool(
        effect_id="tool:0.0", call=ToolCall(id="c", name="lookup", args={})
    )
    [spec] = writes("lookup")
    ctx = CheckContext(spec=spec, agent="lead", path=("tool:0.0",), call_counts={})
    assert isinstance(allow.check(effect, ctx), Block)
    pinned = ctx.model_copy(update={"mcp_server": "fake"})
    assert isinstance(allow.check(effect, pinned), Allow)
    other = ctx.model_copy(update={"mcp_server": "other"})
    assert isinstance(allow.check(effect, other), Block)


def test_make_agent_needs_the_ledger_for_a_server_and_nothing_more():
    brain = ToolLoopBrain("lead", "p", [], mcp=["fake"])
    with pytest.raises(FailClosed, match="ledger"):
        make_agent(brain)
    make_agent(brain, extensions=[LedgerExtension(SQLiteLedgerStore(":memory:"))])


def lead(folder, servers=("fake",)):
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "lead.md").write_text(
        f"---\ndescription: d\nmcp: [{', '.join(servers)}]\n---\nYou investigate.\n"
    )
    return folder


def test_from_dir_reads_mcp_yaml_and_a_given_server_replaces_its_entry(
    tmp_path, fake_mcp_server
):
    fake_mcp_server.set_tools([mcp_tool("lookup"), mcp_tool("pay")])
    folder = lead(tmp_path / "agents")
    command = ", ".join(f'"{part}"' for part in fake_mcp_server.command())
    (folder / "mcp.yaml").write_text(
        f"fake:\n  transport: stdio\n  command: [{command}]\n"
        "  tools:\n    pay: {risk: irreversible, approval: true}\n"
    )
    h = Harness.from_dir(folder, model=ScriptedModel({}), home=tmp_path / "home")
    shown = h.explain()["mcp"]["fake"]["tools"]
    assert shown["pay"]["risk"] == "irreversible" and shown["pay"]["approval"]
    assert shown["lookup"]["risk"] == "write"
    assert h.explain()["agents"]["lead"]["mcp"] == ["fake"]
    provided = {c for e in h.registry.agents["lead"].extensions for c in e.provides}
    assert {"ledger", "approvals"} <= provided
    given = fake_mcp_server.stdio()  # no per-tool config: replaces the yaml entry
    h = Harness.from_dir(
        folder, model=ScriptedModel({}), home=tmp_path / "home2", mcp=[given]
    )
    assert h.explain()["mcp"]["fake"]["tools"]["pay"]["risk"] == "write"


def test_an_inspection_context_lists_credentialed_servers_at_build(
    tmp_path, fake_mcp_server
):
    """An author's inspection context lists a credentialed server at build (#116):
    its annotations reach explain() and a name clash fails the build, through the
    same resolver as runs, and no secret is kept."""
    hint = {"readOnlyHint": True}
    fake_mcp_server.set_tools([mcp_tool("lookup", annotations=hint), mcp_tool("pay")])
    credentials = FakeCredentials()
    server = fake_mcp_server.stdio(
        credentials={"X-Token": "token"},
        tools={"pay": MCPToolConfig(risk="irreversible")},
    )
    brain = ToolLoopBrain("lead", "p", [], mcp=["fake"])
    options = {"model": ScriptedModel({}), "mcp": [server], "credentials": credentials}
    plain = Harness([brain], home=tmp_path / "plain", **options)
    assert plain.explain()["mcp"]["fake"]["tools"].keys() == {"pay"}  # config only
    assert credentials.lookups == []
    author = RunContext(credentials=CredentialsHandle(ref="author"))
    h = Harness([brain], home=tmp_path / "home", inspection=author, **options)
    shown = h.explain()["mcp"]["fake"]["tools"]
    assert shown["lookup"]["annotations"] == hint
    assert shown["pay"]["risk"] == "irreversible"
    assert credentials.lookups == [("author", "token")]
    secret = credentials.sentinel("token", "author")
    assert secret not in json.dumps(h.explain())
    files = [p for p in (tmp_path / "home").rglob("*") if p.is_file()]
    assert not [p for p in files if secret.encode() in p.read_bytes()]

    @tool
    def lookup(value: str) -> str:
        """Look a value up."""
        return value

    with pytest.raises(FailClosed, match="'lookup'"):
        Harness(
            [brain],
            tools=[lookup],
            home=tmp_path / "clash",
            inspection=author,
            **options,
        )
    missing = {**options, "credentials": FakeCredentials(missing={"token"})}
    with pytest.raises(CredentialMissing, match=r"'token'.*'author'"):
        Harness([brain], home=tmp_path / "missing", inspection=author, **missing)


def test_mcp_yaml_must_map_names_to_servers(tmp_path):
    folder = lead(tmp_path / "agents")
    (folder / "mcp.yaml").write_text("- fake\n")
    with pytest.raises(ValueError, match=r"mcp\.yaml"):
        Harness.from_dir(folder, model=ScriptedModel({}), home=tmp_path / "home")


def test_an_agent_naming_an_unknown_server_fails_at_build(tmp_path):
    with pytest.raises((ValueError, FailClosed), match="'nowhere'"):
        Harness.from_dir(
            lead(tmp_path / "agents", ["nowhere"]),
            model=ScriptedModel({}),
            home=tmp_path / "home",
        )


def test_a_configured_approval_fails_closed_for_an_agent_without_approvals(
    tmp_path, fake_mcp_server
):
    """An explicit Agent gets no extensions from the layer (invariant 9)."""
    server = fake_mcp_server.stdio(tools={"publish": MCPToolConfig(approval=True)})
    brain = ToolLoopBrain("lead", "p", [], mcp=["fake"])
    ledger = LedgerExtension(SQLiteLedgerStore(tmp_path / "ledger.sqlite"))
    agent = make_agent(brain, extensions=[ledger])
    with pytest.raises(FailClosed, match="approvals"):
        Harness([agent], model=ScriptedModel({}), home=tmp_path / "home", mcp=[server])


class Listed:
    """Server tool lists without a server: what the pin step stores."""

    def __init__(self, specs):
        self.specs = specs

    async def pin(self, server, context):
        return list(self.specs)


async def run_pinned(tmp_path, brain, specs, extensions):
    from contract.pinning import Pinner
    from contract.sqlite import SQLitePinStore
    from ports.jsonschema import JsonSchemaValidator
    from runtimes.plain import PlainHost

    agent = make_agent(brain, extensions=extensions)
    pinner = Pinner(None, SQLitePinStore(tmp_path / "pins.sqlite"), mcp=Listed(specs))
    model = ScriptedModel({("llm:0",): final("x")})
    host = PlainHost(
        build_registry([agent]),
        model=model,
        tools=Tools(),
        validator=JsonSchemaValidator(),
        pinner=pinner,
    )
    return await host.start("t", "lead", "task"), model


async def test_a_pinned_tool_needing_approval_fails_closed_without_approvals(tmp_path):
    """The pin step checks pinned specs against what the agent loaded (invariant 9)."""
    brain = ToolLoopBrain("lead", "p", [], mcp=["fake"])
    ledger = LedgerExtension(SQLiteLedgerStore(tmp_path / "ledger.sqlite"))
    with pytest.raises(FailClosed, match="approvals"):
        await run_pinned(
            tmp_path, brain, writes("publish", requires_approval=True), [ledger]
        )


async def test_a_pinned_name_clashing_with_a_tool_fails_the_run(tmp_path):
    brain = ToolLoopBrain("lead", "p", writes("lookup"), mcp=["fake"])
    ledger = LedgerExtension(SQLiteLedgerStore(tmp_path / "ledger.sqlite"))
    with pytest.raises(FailClosed, match="lookup"):
        await run_pinned(tmp_path, brain, writes("lookup"), [ledger])


async def test_a_name_two_pinned_servers_list_fails_the_run(tmp_path):
    brain = ToolLoopBrain("lead", "p", [], mcp=["one", "two"])
    ledger = LedgerExtension(SQLiteLedgerStore(tmp_path / "ledger.sqlite"))
    with pytest.raises(FailClosed, match="lookup"):
        await run_pinned(tmp_path, brain, writes("lookup"), [ledger])


async def test_the_model_sees_the_pinned_tools_after_its_own(tmp_path):
    brain = ToolLoopBrain("lead", "p", writes("own"), mcp=["fake"])
    ledger = LedgerExtension(SQLiteLedgerStore(tmp_path / "ledger.sqlite"))
    status, model = await run_pinned(tmp_path, brain, writes("remote"), [ledger])
    assert status.result.status == "done"
    assert [t.name for t in model.requests[0].tools] == [
        "own",
        "remote",
        "final_answer",
    ]


async def test_a_server_tool_named_final_answer_never_ends_a_run(tmp_path):
    brain = ToolLoopBrain("lead", "p", [], mcp=["fake"])
    ledger = LedgerExtension(SQLiteLedgerStore(tmp_path / "ledger.sqlite"))
    with pytest.raises(FailClosed, match="final_answer"):
        await run_pinned(tmp_path, brain, writes("final_answer"), [ledger])


def test_a_server_tool_named_like_a_delegate_fails_at_build(tmp_path, fake_mcp_server):
    """The build-time check reserves what the pin step does (`reserved_names`):
    a custom brain's delegate names too, even with no tool spec of their own."""
    from tests.support import ScriptBrain

    class Lead(ScriptBrain):
        mcp = ("fake",)

    fake_mcp_server.set_tools([mcp_tool("ask_helper")])
    lead = Lead(name="lead", delegates={"ask_helper": "helper"})
    ledger = LedgerExtension(SQLiteLedgerStore(tmp_path / "ledger.sqlite"))
    agents = [
        make_agent(lead, extensions=[ledger]),
        make_agent(ScriptBrain(name="helper"), extensions=[ledger]),
    ]
    with pytest.raises(FailClosed, match="ask_helper"):
        Harness(
            agents,
            model=ScriptedModel({}),
            home=tmp_path / "home",
            mcp=[fake_mcp_server.stdio()],
        )
