"""The M2a test kit (#174) works: each fixture and helper in tests/server.py."""

import asyncio
import json

import jwt
import pytest

from tests.server import (
    FINAL,
    FakeOIDC,
    Gate,
    HeaderAuth,
    ServerProcess,
    leaks,
    parse_sse,
    rows,
    tables,
    trusted_headers,
)
from tests.server_app import FILES, journey_harness, journey_script, seen
from tests.support import backends


def verify(oidc: FakeOIDC, token: str) -> dict:
    """What any verifier would do: the JWKS key by kid, then every claim."""
    key = jwt.PyJWKClient(oidc.jwks_url, cache_keys=False).get_signing_key_from_jwt(
        token
    )
    return jwt.decode(
        token, key.key, algorithms=["RS256"], audience=oidc.audience, issuer=oidc.issuer
    )


def test_fake_oidc_signs_tokens_its_jwks_verifies(fake_oidc):
    claims = verify(fake_oidc, fake_oidc.token("alice", "acme"))
    assert (claims["sub"], claims["tenant"]) == ("alice", "acme")
    assert fake_oidc.config.issuer == fake_oidc.issuer
    assert fake_oidc.config.jwks_url.endswith("/jwks")
    assert fake_oidc.jwks_fetches >= 1


def test_fake_oidc_makes_each_bad_token(fake_oidc):
    with pytest.raises(jwt.ExpiredSignatureError):
        verify(fake_oidc, fake_oidc.token("alice", "acme", expires_in=-60))
    with pytest.raises(jwt.InvalidIssuerError):
        verify(fake_oidc, fake_oidc.token("alice", "acme", issuer="https://elsewhere"))
    with pytest.raises(jwt.InvalidAudienceError):
        verify(fake_oidc, fake_oidc.token("alice", "acme", audience="another-app"))
    with pytest.raises(jwt.InvalidSignatureError):
        verify(fake_oidc, fake_oidc.token("alice", "acme", foreign_key=True))


def test_fake_oidc_rotates_its_key(fake_oidc):
    old = fake_oidc.token("alice", "acme")
    fake_oidc.rotate()
    new = fake_oidc.token("alice", "acme")
    assert (
        jwt.get_unverified_header(new)["kid"] != jwt.get_unverified_header(old)["kid"]
    )
    assert verify(fake_oidc, new)["sub"] == "alice"
    with pytest.raises(jwt.PyJWKClientError):
        verify(fake_oidc, old)  # only the new key is published


def test_header_auth_trusts_only_both_headers():
    from server.auth import Unauthorized

    caller = HeaderAuth().authenticate(trusted_headers("bob", "globex"))
    assert (caller.user_id, caller.tenant_id) == ("bob", "globex")
    with pytest.raises(Unauthorized):
        HeaderAuth().authenticate({"x-test-user": "bob"})


def test_parse_sse_reads_ids_types_and_json():
    body = (
        ": keep-alive\n\n"
        'id: 7\nevent: RUN_STARTED\ndata: {"type": "RUN_STARTED"}\n\n'
        'id: 8\nevent: TEXT_MESSAGE_CONTENT\ndata: {"type":\ndata: "X"}\n\n'
    )
    events = parse_sse(body)
    assert [(e.id, e.event) for e in events] == [
        (7, "RUN_STARTED"),
        (8, "TEXT_MESSAGE_CONTENT"),
    ]
    assert events[1].data == {"type": "X"}


async def test_gate_holds_until_opened():
    gate = Gate()
    held = asyncio.create_task(gate.hold())
    await asyncio.wait_for(gate.entered.wait(), 1)
    assert not held.done()
    gate.open()
    await asyncio.wait_for(held, 1)
    assert gate.calls == 1


async def test_fake_secret_manager_serves_logs_and_loses(fake_secret_manager):
    fake_secret_manager.put("user-42-github", "s3cret")
    assert await fake_secret_manager.read("user-42-github") == "s3cret"
    fake_secret_manager.lose("user-42-github")
    assert await fake_secret_manager.read("user-42-github") is None
    assert await fake_secret_manager.read("never-put") is None
    assert fake_secret_manager.lookups == ["user-42-github"] * 2 + ["never-put"]


@pytest.mark.parametrize("tmp_stores", backends(None), indirect=True)
def test_previous_schema_has_every_store_with_rows(previous_schema):
    found = previous_schema.tables
    assert {"ledger", "approvals", "pins", "attempts", "outbox", "recordings"} <= set(
        found
    )
    assert {"langgraph_stamps", "langgraph_answers", "model_call_marks"} <= set(found)
    assert not set(found) & {"checkpoints", "writes", "checkpoint_blobs"}
    assert all(previous_schema.rows()[table] for table in found), "a table is empty"
    assert ("context", "text") in [
        (c, t.lower()) for c, t in found["recorded_runs"]
    ]  # ADR 0080's added column is in the previous release


def test_database_helpers_read_sqlite(tmp_path):
    import sqlite3

    path = tmp_path / "x.sqlite"
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE t (a TEXT, b INTEGER)")
        db.execute("INSERT INTO t VALUES ('needle here', 2)")
    assert tables(path) == {"t": [("a", "TEXT"), ("b", "INTEGER")]}
    assert rows(path, "t") == [("needle here", "2")]
    assert rows(path, "t", ["b"]) == [("2",)]
    assert leaks(["needle"], path, view={"x": "no"}) == {"table:t": ["needle"]}


async def test_api_client_reaches_the_run_routes(api_client, tmp_path):
    api = await api_client(
        FILES, None, auth="header", harness=journey_harness(tmp_path)
    )
    client = api.client("alice", "acme")
    made = await client.post("/threads")
    assert made.status_code == 200  # #175 built it
    thread = made.json()["thread_id"]  # the caller's tenant's (S3, #176)
    cancelled = await client.post(f"/threads/{thread}/runs/r/cancel")
    assert cancelled.status_code == 404, cancelled.text
    assert cancelled.json() == {"detail": f"no run 'r' on thread {thread!r}"}
    assert {"done", "stopped", "failed"} == set(FINAL)


def test_journey_scenario_scripts_every_model_call(tmp_path):
    script = journey_script()
    assert sorted(script) == [
        ("llm:0",),
        ("llm:1",),
        ("llm:2",),
        ("llm:3",),
        ("llm:4",),
    ]
    assert seen(tmp_path) == []


def test_server_process_serves_and_dies(tmp_path):
    import httpx

    server = ServerProcess(tmp_path / "srv", "journey")
    (tmp_path / "srv").mkdir()
    server.start()
    try:
        headers = trusted_headers("a", "b")
        made = httpx.post(f"{server.url}/threads", headers=headers)
        thread = made.json()["thread_id"]  # the caller's tenant's (S3, #176)
        response = httpx.post(
            f"{server.url}/threads/{thread}/runs/r/cancel", headers=headers
        )
        assert response.status_code == 404, response.text
    finally:
        server.kill()
    assert server.process is not None and server.process.returncode == -9
    assert json.loads(json.dumps({"ok": True}))


def test_server_process_reports_a_logged_stub(tmp_path):
    server = ServerProcess(tmp_path, "journey")
    (tmp_path / "server.log").write_text("NotImplementedError: route stub\n")
    with pytest.raises(NotImplementedError, match="route stub"):
        server.stub()
