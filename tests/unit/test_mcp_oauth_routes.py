"""#103 (S4, ADR 0119): connecting an MCP server over HTTP, then a run using it."""

import base64
import os
from urllib.parse import parse_qs, urlparse

import pytest

from ports.mcp import TOKEN_KEY, MCPToolConfig
from ports.secrets import SecretManagerCredentials
from server.app import create_app
from tests.server import API, FakeSecretManager, HeaderAuth, service_harness
from tests.support import ScriptedModel, final, mcp_tool, response

pytestmark = pytest.mark.unit

LEAD = "---\ndescription: Searches docs\nmcp: [docs]\n---\nYou search.\n"
TEMPLATE = "{kind}-{id}-{name}"


@pytest.fixture
async def api(tmp_path, fake_mcp_server):
    fake_mcp_server.set_tools([mcp_tool("search")])
    fake_mcp_server.log_credentials("Authorization")
    fake_mcp_server.oauth(
        codes={
            "CODE-A": {"access_token": "AT-A", "token_type": "Bearer", "expires_in": 60}
        }
    )
    store = FakeSecretManager(
        {f"tenant-acme-{TOKEN_KEY}": base64.urlsafe_b64encode(os.urandom(32)).decode()}
    )
    model = ScriptedModel(
        {
            ("llm:0",): response(calls=[("c0", "search", {"value": "fences"})]),
            ("llm:1",): final("found"),
        }
    )
    harness = service_harness(
        tmp_path,
        {"lead": LEAD},
        model,
        credentials=SecretManagerCredentials(store, template=TEMPLATE),
        mcp=[
            fake_mcp_server.http(
                "docs", oauth=True, tools={"search": MCPToolConfig(risk="read")}
            )
        ],
        mcp_redirect_uri="https://app.example/connected",
    )
    made = API(harness=harness, app=create_app(harness, auth=HeaderAuth()), oidc=None)
    yield made
    await made.close()
    harness.close()


async def test_a_caller_connects_a_server_and_their_run_uses_it(api, fake_mcp_server):
    alice, bob = api.client("alice", "acme"), api.client("bob", "acme")
    started = await alice.post("/mcp/docs/authorize")
    assert started.status_code == 200, started.text
    url = started.json()["authorization_url"]
    state = parse_qs(urlparse(url).query)["state"][0]

    stolen = await bob.post(
        "/mcp/oauth/callback", json={"code": "CODE-A", "state": state}
    )
    assert stolen.status_code == 404
    done = await alice.post(
        "/mcp/oauth/callback", json={"code": "CODE-A", "state": state}
    )
    assert done.status_code == 200, done.text
    assert done.json() == {"server": "docs", "status": "connected"}

    thread, run, _ = await api.start(alice, "lead", "Search the docs")
    listed = await api.wait(alice, thread, run, "done", "failed")
    assert listed["status"] == "done", listed
    [call] = fake_mcp_server.calls("search")
    assert call["credentials"]["Authorization"] == "Bearer AT-A"

    # Bob never connected: his run can't reach the server.
    thread, run, _ = await api.start(bob, "lead", "Search the docs")
    assert (await api.wait(bob, thread, run, "done", "failed"))["status"] == "failed"
    assert len(fake_mcp_server.calls("search")) == 1

    actions = [(x.who, x.action, x.outcome, x.detail) for x in api.audit("acme")]
    assert (
        "alice",
        "POST /mcp/{server}/authorize",
        "200",
        {"server": "docs"},
    ) in actions
    assert ("bob", "POST /mcp/oauth/callback", "404", {}) in actions
    assert ("alice", "POST /mcp/oauth/callback", "200", {"server": "docs"}) in actions


async def test_unknown_servers_and_tenants_without_a_key(api):
    alice = api.client("alice", "acme")
    assert (await alice.post("/mcp/nope/authorize")).status_code == 404
    other = api.client("carol", "globex")
    refused = await other.post("/mcp/docs/authorize")
    assert refused.status_code == 409
    assert TOKEN_KEY in refused.json()["detail"]
    unknown = await alice.post("/mcp/oauth/callback", json={"code": "c", "state": "s"})
    assert unknown.status_code == 404
    assert (await api.anonymous().post("/mcp/docs/authorize")).status_code == 401
