"""U64 (M2a, #103): the credentials broker (S4, K6, P3, ADR 0083).

`SecretManagerCredentials` over `fake_secret_manager` with the template
`{kind}-{id}-{name}`: the handle `user:42` and the name `GITHUB_TOKEN` read the
path `user-42-GITHUB_TOKEN`. A tenant's MCP token key is the secret `TOKEN_KEY`
for the handle `tenant:<tenant id>`.
"""

import asyncio
import base64
import json
import os

import pytest
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken
from pydantic import SecretStr

from agents.tools import tool
from kernel.context import CredentialMissing, CredentialsHandle, RunContext
from kernel.ports import Finished, Paused, ToolContext
from ports.mcp import TOKEN_KEY, MCPTokens
from ports.otel import OpenTelemetryObserver
from ports.secrets import SecretManagerCredentials
from runtimes.wiring import Backend
from tests.blocks import SecretSentinels, seen
from tests.server import leaks, service_harness
from tests.support import ScriptedModel, final, mcp_tool, response, stub_xfail

TEMPLATE = "{kind}-{id}-{name}"
HANDLE = CredentialsHandle(ref="user:42")
CONTEXT = RunContext(user_id="42", tenant_id="acme", credentials=HANDLE)
LEAD = """---
description: Fetches from GitHub and publishes
tools: [fetch, publish]
---
You fetch and publish.
"""
USED: list[bool] = []


@tool
async def fetch(repo: str, ctx: ToolContext) -> str:
    """Fetch a repository's open issues."""
    token = await ctx.secret("GITHUB_TOKEN")
    USED.append(bool(token.get_secret_value()))
    return f"{repo}: 3 open issues"


@tool(risk="write", approval=True)
def publish(text: str) -> str:
    """Publish a report."""
    return "published"


def fernet_key() -> SecretStr:
    return SecretStr(base64.urlsafe_b64encode(os.urandom(32)).decode())


def script():
    return {
        ("llm:0",): response(
            calls=[
                ("c0", "fetch", {"repo": "harness"}),
                ("c1", "publish", {"text": "r"}),
            ]
        ),
        ("llm:1",): response(calls=[("c2", "fetch", {"repo": "harness"})]),
        ("llm:2",): final("done"),
    }


@pytest.fixture(autouse=True)
def fresh():
    USED.clear()


@stub_xfail("#103")
async def test_U64_a_tool_secret_resolves_through_the_template_in_its_step(
    tmp_path, fake_secret_manager, span_exporter
):
    sentinel = SecretSentinels().secret
    fake_secret_manager.put("user-42-GITHUB_TOKEN", sentinel)
    home = tmp_path / "home"
    audit = Backend(home / "harness.sqlite").audit
    broker = SecretManagerCredentials(
        fake_secret_manager, template=TEMPLATE, audit=audit
    )
    # Directly first: a tool step reports a resolver's failure as the tool's.
    assert (await broker.resolve(HANDLE, "GITHUB_TOKEN")).get_secret_value() == sentinel
    fake_secret_manager.lookups.clear()
    model = ScriptedModel(script())
    h = service_harness(
        tmp_path,
        {"lead": LEAD},
        model,
        tools=[fetch, publish],
        credentials=broker,
        observers=[OpenTelemetryObserver(span_exporter.provider, content=True)],
    )
    paused = await h.run("lead", "Report on harness", thread="t", context=CONTEXT)
    assert isinstance(paused, Paused)
    assert fake_secret_manager.lookups == ["user-42-GITHUB_TOKEN"]
    [request] = paused.requests
    done = await h.resume(paused, {request.approval_id: h.approve(request, "Mi")})
    assert isinstance(done, Finished) and done.result.status == "done"
    # Again after the resume, from the saved handle.
    assert fake_secret_manager.lookups == ["user-42-GITHUB_TOKEN"] * 2
    assert USED == [True, True]

    # The secret is nowhere: no store row, recording, span, event, audit line or view.
    found = leaks(
        [sentinel],
        h.database,
        spans=span_exporter.spans(),
        events=Backend(h.database).outbox.read(0),
        audit=[line.model_dump(mode="json") for line in audit.lines()],
        views=[seen(r) for r in model.requests],
    )
    assert found == {}

    lines = [line for line in audit.lines() if line.action == "secret"]
    assert len(lines) == 3  # the direct lookup and the tool's two
    for line in lines:
        assert (line.who, line.outcome) == ("user:42", "found")
        assert line.detail.get("name") == "GITHUB_TOKEN"
        assert sentinel not in json.dumps(line.model_dump(mode="json"))


@stub_xfail("#103")
async def test_U64_a_missing_secret_raises_credential_missing(
    tmp_path, fake_secret_manager
):
    audit = Backend(tmp_path / "audit.sqlite").audit
    broker = SecretManagerCredentials(
        fake_secret_manager, template=TEMPLATE, audit=audit
    )
    fake_secret_manager.put("user-42-GITHUB_TOKEN", "value-1")
    assert (
        await broker.resolve(HANDLE, "GITHUB_TOKEN")
    ).get_secret_value() == "value-1"
    fake_secret_manager.lose("user-42-GITHUB_TOKEN")
    with pytest.raises(CredentialMissing):
        await broker.resolve(HANDLE, "GITHUB_TOKEN")
    with pytest.raises(CredentialMissing):
        await broker.resolve(HANDLE, "NEVER_SET")
    with pytest.raises(CredentialMissing):
        await broker.resolve(None, "GITHUB_TOKEN")  # no handle: no per-user secret
    outcomes = [line.outcome for line in audit.lines() if line.action == "secret"]
    assert outcomes[:3] == ["found", "missing", "missing"]
    assert "value-1" not in json.dumps(
        [line.model_dump(mode="json") for line in audit.lines()]
    )


@stub_xfail("#103")
@pytest.mark.parametrize("database", ["sqlite", "postgres"])
async def test_U64_mcp_tokens_are_encrypted_per_user_and_tenant(
    tmp_path, database, request
):
    if database == "postgres":
        from tests.support import postgres_schema

        context = postgres_schema()
        url = context.__enter__()
        request.addfinalizer(lambda: context.__exit__(None, None, None))
        where = url
    else:
        where = tmp_path / "tokens.sqlite"
    acme, globex = fernet_key(), fernet_key()
    access, refresh = "AT-SENTINEL-5e1d07", "RT-SENTINEL-9a44c2"
    mine = MCPTokens(where, server="docs", user_id="42", tenant_id="acme", key=acme)
    assert await mine.get_tokens() is None
    await mine.set_tokens(
        OAuthToken(access_token=access, refresh_token=refresh, expires_in=3600)
    )
    info = OAuthClientInformationFull(
        client_id="harness", redirect_uris=["http://localhost/cb"]
    )
    await mine.set_client_info(info)
    tokens = await mine.get_tokens()
    assert tokens is not None and (tokens.access_token, tokens.refresh_token) == (
        access,
        refresh,
    )
    assert (await mine.get_client_info()).client_id == "harness"
    assert leaks([access, refresh], where) == {}, "a row holds no plaintext"

    stolen = MCPTokens(where, server="docs", user_id="42", tenant_id="acme", key=globex)
    assert await stolen.get_tokens() is None, "another tenant's key can't open it"
    other = MCPTokens(
        where, server="docs", user_id="42", tenant_id="globex", key=globex
    )
    assert await other.get_tokens() is None
    other_user = MCPTokens(
        where, server="docs", user_id="43", tenant_id="acme", key=acme
    )
    assert await other_user.get_tokens() is None
    again = MCPTokens(where, server="docs", user_id="42", tenant_id="acme", key=acme)
    assert (await again.get_tokens()).access_token == access


@stub_xfail("#103")
async def test_U64_expired_mcp_tokens_are_refreshed_through_the_sdk(
    tmp_path, fake_secret_manager, fake_mcp_server
):
    key = fernet_key()
    fake_secret_manager.put(f"tenant-acme-{TOKEN_KEY}", key.get_secret_value())
    fake_mcp_server.set_tools([mcp_tool("search")])
    fake_mcp_server.log_credentials("Authorization")
    fake_mcp_server.oauth(
        valid=[],  # the stored token has expired at the server too
        refresh={
            "RT-OLD": {
                "access_token": "AT-NEW-0c7e",
                "token_type": "Bearer",
                "expires_in": 3600,
                "refresh_token": "RT-NEW",
            }
        },
    )
    server = fake_mcp_server.http("docs", oauth=True)
    home = tmp_path / "home"
    database = home / "harness.sqlite"
    home.mkdir()
    stored = MCPTokens(database, server="docs", user_id="42", tenant_id="acme", key=key)
    await stored.set_client_info(
        OAuthClientInformationFull(
            client_id="harness", redirect_uris=["http://localhost/cb"]
        )
    )
    await stored.set_tokens(
        OAuthToken(access_token="AT-OLD", refresh_token="RT-OLD", expires_in=1)
    )
    await asyncio.sleep(1.5)

    lead = "---\ndescription: Searches docs\nmcp: [docs]\n---\nYou search.\n"
    model = ScriptedModel(
        {
            ("llm:0",): response(calls=[("c0", "search", {"value": "fences"})]),
            ("llm:1",): final("found"),
        }
    )
    broker = SecretManagerCredentials(fake_secret_manager, template=TEMPLATE)
    h = service_harness(
        tmp_path, {"lead": lead}, model, credentials=broker, mcp=[server]
    )
    done = await h.run("lead", "Search the docs", thread="t", context=CONTEXT)
    assert isinstance(done, Finished) and done.result.status == "done"

    grants = fake_mcp_server.token_requests()
    assert grants and grants[0]["grant_type"] == "refresh_token"
    assert grants[0]["refresh_token"] == "RT-OLD"
    [call] = fake_mcp_server.calls("search")
    assert call["credentials"]["Authorization"] == "Bearer AT-NEW-0c7e"
    refreshed = await MCPTokens(
        database, server="docs", user_id="42", tenant_id="acme", key=key
    ).get_tokens()
    assert refreshed is not None and refreshed.access_token == "AT-NEW-0c7e"
    assert leaks(["AT-NEW-0c7e", "RT-NEW"], database) == {}
