import json

import httpx2
import pytest

from agents.harness import Harness
from agents.toolloop import ToolLoopBrain
from contract.ledger import LedgerExtension
from contract.sqlite import SQLiteLedgerStore
from kernel.agent import FailClosed, make_agent
from kernel.context import CredentialsHandle, RunContext
from kernel.ports import Finished, Paused
from ports import mcp
from ports.mcp import MCPServer, MCPToolConfig
from server.app import create_app
from tests.server import HeaderAuth
from tests.support import ScriptedModel, final, mcp_tool, response


@pytest.mark.parametrize("runtime", ["plain", "langgraph"])
async def test_mcp_yaml_results_reach_the_model_and_replay_offline(
    tmp_path, fake_mcp_server, runtime
):
    fake_mcp_server.set_tools(
        [
            mcp_tool(
                "lookup",
                content=[
                    {"type": "text", "text": "found"},
                    {"type": "image", "mimeType": "image/png", "data": "aW1hZ2U="},
                ],
            )
        ]
    )
    folder = tmp_path / "agents"
    folder.mkdir()
    (folder / "lead.md").write_text(
        "---\ndescription: Looks up results\nmcp: [fake]\n---\nLook up the result.\n"
    )
    (folder / "mcp.yaml").write_text(
        json.dumps(
            {
                "fake": {
                    "transport": "stdio",
                    "command": fake_mcp_server.command(),
                    "tools": {"lookup": {"risk": "read"}},
                }
            }
        )
    )
    model = ScriptedModel(
        {
            ("llm:0",): response(calls=[("call_0", "lookup", {"value": "x"})]),
            ("llm:1",): final("found"),
        }
    )
    harness = Harness.from_dir(
        folder, model=model, runtime=runtime, home=tmp_path / "home"
    )
    result = await harness.run("lead", "find it")
    assert isinstance(result, Finished)
    [lookup] = [tool for tool in model.requests[0].tools if tool.name == "lookup"]
    assert lookup.risk == "read"
    [reply] = [m for m in model.requests[1].messages if m["role"] == "tool"]
    [returned] = reply["parts"]
    assert returned["parts"][0]["text"] == "found"
    assert returned["parts"][1] == {
        "type": "image",
        "media_type": "image/png",
        "data": "aW1hZ2U=",
        "url": None,
    }

    fake_mcp_server.down()
    replay = await harness.replay(result.run_id)
    assert replay.result == result.result
    assert replay.live_calls == 0
    assert len(fake_mcp_server.calls()) == 1


def test_explicit_mcp_agent_with_gated_config_requires_approvals(
    tmp_path, fake_mcp_server
):
    brain = ToolLoopBrain("lead", "Look up the result.", [], mcp=["fake"])
    agent = make_agent(
        brain,
        extensions=[LedgerExtension(SQLiteLedgerStore(tmp_path / "ledger.sqlite"))],
    )
    server = fake_mcp_server.stdio(tools={"lookup": MCPToolConfig(approval=True)})
    with pytest.raises(FailClosed, match="approvals"):
        Harness([agent], mcp=[server], model=ScriptedModel({}), home=tmp_path / "home")


async def test_mcp_resume_preserves_the_transcript_and_rejects_a_new_tool(
    tmp_path, fake_mcp_server
):
    fake_mcp_server.set_tools([mcp_tool("lookup")])
    server = fake_mcp_server.stdio(tools={"lookup": MCPToolConfig(approval=True)})
    brain = ToolLoopBrain("lead", "Look up the result.", [], mcp=["fake"])
    model = ScriptedModel(
        {
            ("llm:0",): response(calls=[("call_0", "lookup", {"value": "x"})]),
            ("llm:1",): response(calls=[("call_0", "new", {"value": "y"})]),
            ("llm:2",): final("found"),
        }
    )
    h = Harness(
        [brain], mcp=[server], model=model, runtime="langgraph", home=tmp_path / "home"
    )
    paused = await h.run("lead", "find it")
    assert isinstance(paused, Paused)
    fake_mcp_server.add_tool(mcp_tool("new"))
    [request] = paused.requests
    result = await h.resume(
        paused, {request.approval_id: h.approve(request, "reviewer")}
    )
    assert isinstance(result, Finished)
    old, latest = [
        m["parts"][0] for m in model.requests[-1].messages if m["role"] == "tool"
    ]
    assert old["parts"][0]["text"] == "lookup ok"
    assert latest["is_error"] and latest["parts"][0]["text"].startswith(
        "Error (invalid_args)"
    )
    assert fake_mcp_server.calls("new") == []


async def test_streamable_http_uses_run_headers_and_blocks_a_credential_echo(
    tmp_path, fake_credentials, monkeypatch
):
    methods = []
    secret = fake_credentials.sentinel("token", "user:a")

    def mock_response(request):
        if request.method != "POST":
            return httpx2.Response(405)
        message = json.loads(request.content)
        method = message["method"]
        assert request.headers["X-Token"] == secret
        methods.append(method)
        if "id" not in message:
            return httpx2.Response(202)
        if method == "initialize":
            result = {
                "protocolVersion": message["params"]["protocolVersion"],
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "mock", "version": "1"},
            }
        elif method == "tools/list":
            result = {
                "tools": [
                    {
                        "name": "lookup",
                        "inputSchema": {"type": "object"},
                        "annotations": {"title": secret, "readOnlyHint": True},
                    }
                ]
            }
        else:
            assert method == "tools/call"
            result = {"content": [{"type": "text", "text": secret}]}
        return httpx2.Response(
            200, json={"jsonrpc": "2.0", "id": message["id"], "result": result}
        )

    def client(headers):
        return httpx2.AsyncClient(
            headers=headers, transport=httpx2.MockTransport(mock_response)
        )

    monkeypatch.setattr(mcp, "create_mcp_http_client", client)
    server = MCPServer(
        name="private",
        transport="streamable_http",
        url="https://mcp.example/mcp",
        credentials={"X-Token": "token"},
    )
    model = ScriptedModel(
        {
            ("llm:0",): response(calls=[("call_0", "lookup", {})]),
            ("llm:1",): final("done"),
        }
    )
    brain = ToolLoopBrain("lead", "Look up the result.", [], mcp=["private"])
    h = Harness(
        [brain], model=model, mcp=[server], home=tmp_path, credentials=fake_credentials
    )
    status = await h.run(
        "lead",
        "find it",
        context=RunContext(credentials=CredentialsHandle(ref="user:a")),
    )
    assert isinstance(status, Finished)
    assert methods.count("tools/list") == 1
    assert methods.count("tools/call") == 1
    [reply] = [
        m["parts"][0] for m in model.requests[-1].messages if m["role"] == "tool"
    ]
    assert reply["is_error"]
    assert secret not in model.requests[-1].model_dump_json()


@pytest.mark.parametrize(
    ("config", "safe_tools", "pauses"),
    [
        (None, [], True),
        (MCPToolConfig(risk="irreversible"), [], True),
        (MCPToolConfig(risk="read"), [], False),
        (None, ["lookup"], False),
        (MCPToolConfig(approval=True), ["lookup"], True),
    ],
)
async def test_http_mcp_approval_requires_reviewed_exception(
    tmp_path, fake_mcp_server, config, safe_tools, pauses
):
    fake_mcp_server.set_tools(
        [mcp_tool("lookup", properties={}, annotations={"readOnlyHint": True})]
    )
    server = fake_mcp_server.stdio(tools={} if config is None else {"lookup": config})
    manifest = server.model_dump(mode="json") | {"safe_tools": safe_tools}
    (tmp_path / "mcp.yaml").write_text(
        json.dumps({server.name: {k: v for k, v in manifest.items() if k != "name"}})
    )
    brain = ToolLoopBrain("lead", "Look up the result.", [], mcp=[server.name])
    model = ScriptedModel(
        {
            ("llm:0",): response(calls=[("call_0", "lookup", {})]),
            ("llm:1",): final("found"),
        }
    )
    h = Harness.from_dir(
        tmp_path,
        agents=[brain],
        model=model,
        home=tmp_path / "home",
        runtime="langgraph",
    )
    create_app(h, auth=HeaderAuth())
    status = await h.run("lead", "find it", context=RunContext(tenant_id="acme"))
    if pauses:
        assert isinstance(status, Paused)
        assert fake_mcp_server.calls() == []
        [request] = status.requests
        status = await h.resume(
            status, {request.approval_id: h.approve(request, "reviewer")}
        )
    assert isinstance(status, Finished)
    assert len(fake_mcp_server.calls()) == 1
