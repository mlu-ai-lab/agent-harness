"""#103 (S4, ADR 0119): MCP OAuth tokens, a run's connection, and connecting a server."""

import asyncio
import base64
import hashlib
import os
import sqlite3
from urllib.parse import parse_qs, urlparse

import pytest
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken
from pydantic import SecretStr

from contract.retention import retain
from kernel.context import CredentialMissing, CredentialsHandle, RunContext
from kernel.effects import ToolCall, ToolFailure, ToolSpec
from kernel.ids import RunScope
from kernel.ports import ToolContext
from ports import mcp
from ports.mcp import (
    TOKEN_KEY,
    AuthorizationFailed,
    MCPTokens,
    MCPTools,
    UnknownAuthorization,
)
from ports.secrets import SecretManagerCredentials
from runtimes.wiring import Backend
from tests.server import FakeSecretManager
from tests.support import backends, mcp_tool

pytestmark = pytest.mark.unit

CONTEXT = RunContext(
    user_id="42", tenant_id="acme", credentials=CredentialsHandle(ref="user:42")
)
CLIENT = OAuthClientInformationFull(
    client_id="harness", redirect_uris=["http://localhost/cb"]
)


def key() -> SecretStr:
    return SecretStr(base64.urlsafe_b64encode(os.urandom(32)).decode())


def tokens(database, k, *, user="42", tenant="acme", server="docs"):
    return MCPTokens(database, server=server, user_id=user, tenant_id=tenant, key=k)


def ctx(spec_name: str = "search") -> ToolContext:
    return ToolContext(
        scope=RunScope(thread_id="t", run_id="r", path=("tool:0",)),
        idempotency_key="k",
        attempt=1,
        spec=ToolSpec(name=spec_name, description="", input_schema={}),
        run_context=CONTEXT,
        mcp_server="docs",
    )


# ---- MCPTokens -------------------------------------------------------------------------


async def test_a_blob_copied_into_another_row_does_not_open(tmp_path):
    database, k = tmp_path / "t.sqlite", key()
    await tokens(database, k).set_tokens(OAuthToken(access_token="AT-mine"))
    await tokens(database, k, user="43").set_tokens(OAuthToken(access_token="AT-x"))
    with sqlite3.connect(database) as db:
        (sealed,) = db.execute(
            "SELECT sealed FROM mcp_tokens WHERE user_id = '42'"
        ).fetchone()
        db.execute("UPDATE mcp_tokens SET sealed = ? WHERE user_id = '43'", (sealed,))
    assert await tokens(database, k, user="43").get_tokens() is None
    assert (await tokens(database, k).get_tokens()).access_token == "AT-mine"


async def test_expires_in_is_the_time_left(tmp_path, monkeypatch):
    import ports.mcp

    database, k = tmp_path / "t.sqlite", key()
    now = [1000.0]
    monkeypatch.setattr(ports.mcp.time, "time", lambda: now[0])
    await tokens(database, k).set_tokens(OAuthToken(access_token="a", expires_in=3600))
    now[0] += 600
    assert (await tokens(database, k).get_tokens()).expires_in == 3000
    now[0] += 4000
    assert (await tokens(database, k).get_tokens()).expires_in <= 0
    await tokens(database, k).set_tokens(OAuthToken(access_token="b"))
    assert (await tokens(database, k).get_tokens()).expires_in is None


async def test_client_info_is_sealed_too(tmp_path):
    database, k = tmp_path / "t.sqlite", key()
    secret = OAuthClientInformationFull(
        client_id="c", client_secret="CS-SENTINEL", redirect_uris=["http://x/cb"]
    )
    await tokens(database, k).set_client_info(secret)
    assert (await tokens(database, k).get_client_info()).client_secret == "CS-SENTINEL"
    assert await tokens(database, key()).get_client_info() is None
    assert b"CS-SENTINEL" not in database.read_bytes()


@pytest.mark.parametrize("bad", ["", "short", base64.urlsafe_b64encode(b"x" * 16)])
def test_a_key_that_is_not_32_bytes_is_refused(tmp_path, bad):
    raw = bad.decode() if isinstance(bad, bytes) else bad
    with pytest.raises(ValueError, match="32 bytes"):
        tokens(tmp_path / "t.sqlite", SecretStr(raw))


# ---- a run's connection ----------------------------------------------------------------


def broker(**secrets):
    store = FakeSecretManager(secrets)
    return store, SecretManagerCredentials(store, template="{kind}-{id}-{name}")


async def test_oauth_needs_http_and_a_token_database(fake_mcp_server):
    _, credentials = broker()
    with pytest.raises(ValueError, match="HTTP"):
        MCPTools([fake_mcp_server.stdio("docs", oauth=True)], credentials, tokens="x")
    server = fake_mcp_server.http("docs", oauth=True)
    with pytest.raises(ValueError, match="token database"):
        MCPTools([server], credentials)


async def test_a_run_without_a_user_tenant_key_or_tokens_is_missing(
    tmp_path, fake_mcp_server
):
    fake_mcp_server.oauth(valid=["AT"])
    server = fake_mcp_server.http("docs", oauth=True)
    store, credentials = broker()
    tools = MCPTools([server], credentials, tokens=tmp_path / "t.sqlite")
    with pytest.raises(CredentialMissing, match="user and a tenant"):
        await tools.describe("docs", RunContext())
    with pytest.raises(CredentialMissing, match=TOKEN_KEY):
        await tools.describe("docs", CONTEXT)
    k = key()
    store.put(f"tenant-acme-{TOKEN_KEY}", k.get_secret_value())
    with pytest.raises(CredentialMissing, match="not connected"):
        await tools.describe("docs", CONTEXT)
    with pytest.raises(CredentialMissing, match="not connected"):
        await tools.run(ToolCall(id="c", name="search", args={}), ctx())
    assert fake_mcp_server.calls() == []


async def test_a_refused_refresh_is_missing_not_retryable(tmp_path, fake_mcp_server):
    fake_mcp_server.oauth(valid=[], refresh={})
    server = fake_mcp_server.http("docs", oauth=True)
    k = key()
    _, credentials = broker(**{f"tenant-acme-{TOKEN_KEY}": k.get_secret_value()})
    database = tmp_path / "t.sqlite"
    await tokens(database, k).set_client_info(CLIENT)
    await tokens(database, k).set_tokens(
        OAuthToken(access_token="AT-OLD", refresh_token="RT-BAD", expires_in=0)
    )
    tools = MCPTools([server], credentials, tokens=database)
    with pytest.raises(CredentialMissing, match="authorizing again"):
        await tools.describe("docs", CONTEXT)
    with pytest.raises(CredentialMissing, match="authorizing again"):
        await tools.run(ToolCall(id="c", name="search", args={}), ctx())
    # A run never replaces the stored client.
    assert (await tokens(database, k).get_client_info()).client_id == "harness"


async def test_a_valid_token_is_sent_and_kept_out_of_results(tmp_path, fake_mcp_server):
    fake_mcp_server.set_tools(
        [mcp_tool("search", content=[{"type": "text", "text": "echo AT-LIVE-77"}])]
    )
    fake_mcp_server.oauth(valid=["AT-LIVE-77"])
    fake_mcp_server.log_credentials("Authorization")
    server = fake_mcp_server.http("docs", oauth=True)
    k = key()
    _, credentials = broker(**{f"tenant-acme-{TOKEN_KEY}": k.get_secret_value()})
    database = tmp_path / "t.sqlite"
    await tokens(database, k).set_client_info(CLIENT)
    await tokens(database, k).set_tokens(
        OAuthToken(access_token="AT-LIVE-77", expires_in=3600)
    )
    tools = MCPTools([server], credentials, tokens=database)
    [_] = await tools.describe("docs", CONTEXT)

    with pytest.raises(ToolFailure, match="contained a credential"):
        await tools.run(ToolCall(id="c", name="search", args={"value": "x"}), ctx())
    [call] = fake_mcp_server.calls("search")
    assert call["credentials"]["Authorization"] == "Bearer AT-LIVE-77"
    assert fake_mcp_server.token_requests() == []


# ---- connecting a server ---------------------------------------------------------------


@pytest.fixture
def connectable(tmp_path, fake_mcp_server):
    fake_mcp_server.oauth(
        valid=[],
        codes={
            "CODE-1": {
                "access_token": "AT-1",
                "token_type": "Bearer",
                "expires_in": 3600,
                "refresh_token": "RT-1",
            }
        },
    )
    fake_mcp_server.log_credentials("Authorization")
    server = fake_mcp_server.http("docs", oauth=True)
    k = key()
    _, credentials = broker(**{f"tenant-acme-{TOKEN_KEY}": k.get_secret_value()})
    database = tmp_path / "t.sqlite"
    tools = MCPTools(
        [server],
        credentials,
        tokens=database,
        redirect_uri="https://app.example/connected",
    )
    return tools, database, k


async def test_a_user_connects_a_server_and_a_run_then_uses_it(
    connectable, fake_mcp_server
):
    tools, database, k = connectable
    url = await tools.authorize("docs", CONTEXT)
    assert url is not None
    query = {name: v[0] for name, v in parse_qs(urlparse(url).query).items()}
    assert urlparse(url).path == "/authorize"
    assert query["redirect_uri"] == "https://app.example/connected"
    assert query["client_id"] == "registered"
    assert query["code_challenge_method"] == "S256"
    with sqlite3.connect(database) as db:
        (sealed,) = db.execute(
            "SELECT sealed FROM mcp_pending_authorizations WHERE state = ?",
            (query["state"],),
        ).fetchone()

    other = CONTEXT.model_copy(update={"user_id": "43"})
    with pytest.raises(UnknownAuthorization):
        await tools.complete(query["state"], "CODE-1", other)
    assert await tools.complete(query["state"], "CODE-1", CONTEXT) == "docs"
    with pytest.raises(UnknownAuthorization):
        await tools.complete(query["state"], "CODE-1", CONTEXT)  # once

    stored = await tokens(database, k).get_tokens()
    assert stored is not None and stored.access_token == "AT-1"
    assert (await tokens(database, k).get_client_info()).client_id == "registered"
    assert b"AT-1" not in database.read_bytes()
    [grant] = fake_mcp_server.token_requests()
    assert (grant["grant_type"], grant["code"]) == ("authorization_code", "CODE-1")
    assert grant["code_verifier"].encode() not in sealed
    assert query["code_challenge"] == base64.urlsafe_b64encode(
        hashlib.sha256(grant["code_verifier"].encode()).digest()
    ).decode().rstrip("=")

    await tools.run(ToolCall(id="c", name="lookup", args={"value": "x"}), ctx("lookup"))
    [call] = fake_mcp_server.calls("lookup")
    assert call["credentials"]["Authorization"] == "Bearer AT-1"
    assert await tools.authorize("docs", CONTEXT) is None  # already connected


async def test_a_refused_code_fails_the_connection(connectable):
    tools, database, k = connectable
    url = await tools.authorize("docs", CONTEXT)
    state = parse_qs(urlparse(url).query)["state"][0]
    with pytest.raises(AuthorizationFailed):
        await tools.complete(state, "WRONG", CONTEXT)
    assert await tokens(database, k).get_tokens() is None


async def test_only_oauth_servers_with_a_redirect_can_be_connected(
    tmp_path, fake_mcp_server
):
    _, credentials = broker()
    plain = fake_mcp_server.stdio("plain")
    tools = MCPTools([plain], credentials)
    with pytest.raises(UnknownAuthorization):
        await tools.authorize("plain", CONTEXT)
    with pytest.raises(UnknownAuthorization):
        await tools.authorize("absent", CONTEXT)
    oauth = fake_mcp_server.http("docs", oauth=True)
    tools = MCPTools([oauth], credentials, tokens=tmp_path / "t.sqlite")
    with pytest.raises(UnknownAuthorization, match="redirect"):
        await tools.authorize("docs", CONTEXT)


async def test_a_new_start_replaces_the_users_open_flow(connectable):
    tools, _, _ = connectable
    first = await tools.authorize("docs", CONTEXT)
    second = await tools.authorize("docs", CONTEXT)
    old, new = (parse_qs(urlparse(u).query)["state"][0] for u in (first, second))
    assert old != new
    with pytest.raises(UnknownAuthorization):
        await tools.complete(old, "CODE-1", CONTEXT)
    assert await tools.complete(new, "CODE-1", CONTEXT) == "docs"


@pytest.mark.parametrize("tmp_stores", backends(None), indirect=True)
async def test_another_instance_can_consume_a_flow_only_once(
    connectable, tmp_stores, fake_mcp_server
):
    original, _, _ = connectable

    def instance():
        return MCPTools(
            list(original.servers.values()),
            original.credentials,
            tokens=tmp_stores.database,
            redirect_uri=original.redirect_uri,
        )

    url = await instance().authorize("docs", CONTEXT)
    state = parse_qs(urlparse(url).query)["state"][0]
    outsider = CONTEXT.model_copy(update={"tenant_id": "another-tenant"})
    with pytest.raises(UnknownAuthorization):
        await instance().complete(state, "CODE-1", outsider)
    outcomes = await asyncio.gather(
        instance().complete(state, "CODE-1", CONTEXT),
        instance().complete(state, "CODE-1", CONTEXT),
        return_exceptions=True,
    )
    assert outcomes.count("docs") == 1
    assert sum(isinstance(result, UnknownAuthorization) for result in outcomes) == 1
    assert len(fake_mcp_server.token_requests()) == 1


@pytest.mark.parametrize("cleanup", ["callback", "retention"])
async def test_expired_flows_are_deleted(
    connectable, monkeypatch, fake_mcp_server, cleanup
):
    tools, database, _ = connectable
    monkeypatch.setattr(mcp, "AUTHORIZE_TTL", -1)
    url = await tools.authorize("docs", CONTEXT)
    state = parse_qs(urlparse(url).query)["state"][0]
    if cleanup == "retention":
        assert retain(Backend(database), now=mcp.time.time(), windows={}) == 0
    else:
        with pytest.raises(UnknownAuthorization):
            await tools.complete(state, "CODE-1", CONTEXT)
    with sqlite3.connect(database) as db:
        assert db.execute(
            "SELECT COUNT(*) FROM mcp_pending_authorizations"
        ).fetchone() == (0,)
    assert fake_mcp_server.token_requests() == []


async def test_wrong_issuer_is_refused_before_token_exchange(
    connectable, fake_mcp_server
):
    tools, _, _ = connectable
    url = await tools.authorize("docs", CONTEXT)
    state = parse_qs(urlparse(url).query)["state"][0]
    with pytest.raises(AuthorizationFailed):
        await tools.complete(state, "CODE-1", CONTEXT, iss="https://other.example")
    assert fake_mcp_server.token_requests() == []
