"""F2-S1, S2, S4 (#437), through the HTTP and run API seams."""

import httpx
import pytest

from agents.tools import tool
from kernel.ports import RunContext, ToolContext
from server.tailscale import create_tailscale_app
from tests.server import API, service_harness
from tests.support import ScriptedModel, final, response, stub_xfail

pytestmark = stub_xfail("#437")
MARKER = "fixture-serve-marker"
LOGIN = "owner@tailnet.example"
IDENTITIES = {
    LOGIN: RunContext(user_id="alice", tenant_id="acme"),
    "other@tailnet.example": RunContext(user_id="alice", tenant_id="other"),
}
SERVE_HEADERS = {"Tailscale-User-Login": LOGIN, "Tailscale-Serve-Marker": MARKER}


@tool
def whoami(ctx: ToolContext) -> str:
    """Return the identity the harness used for this run."""
    return f"{ctx.run_context.user_id}@{ctx.run_context.tenant_id}"


@pytest.fixture
def harness(tmp_path):
    instance = service_harness(
        tmp_path,
        {"lead": "---\ndescription: Identify the caller\ntools: [whoami]\n---\n"},
        ScriptedModel(
            {
                ("llm:0",): response(calls=[("identify", "whoami", {})]),
                ("llm:1",): final("Identity checked"),
            }
        ),
        tools=[whoami],
    )
    try:
        yield instance
    finally:
        instance.close()


def client(app, headers, peer="127.0.0.1"):
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, client=(peer, 49321)),
        base_url="http://harness.test",
        headers=headers,
    )


async def test_F2_S1_trusted_loopback_uses_mapped_identity(harness):
    app = create_tailscale_app(harness, identities=IDENTITIES, serve_marker=MARKER)
    api = API(harness, app, None)
    async with app.router.lifespan_context(app), client(app, SERVE_HEADERS) as owner:
        thread, run, _ = await api.start(owner, "lead", "Who am I?")
        await api.wait(owner, thread, run, "done")
        stream = await api.stream(owner, thread, run)
    results = [
        event.data for event in stream if event.data["type"] == "TOOL_CALL_RESULT"
    ]
    assert len(results) == 1
    assert "alice@acme" in results[0]["content"]
    [started] = [
        line
        for line in api.audit()
        if line.thread_id == thread and line.action == "POST /threads/{thread_id}/runs"
    ]
    assert (started.who, started.tenant_id) == ("alice", "acme")


@pytest.mark.parametrize(
    ("peer", "headers"),
    [
        pytest.param("192.0.2.10", SERVE_HEADERS, id="non-loopback"),
        pytest.param("127.0.0.1", {"Tailscale-User-Login": LOGIN}, id="missing-marker"),
        pytest.param(
            "127.0.0.1",
            SERVE_HEADERS | {"Tailscale-Serve-Marker": "wrong-marker"},
            id="wrong-marker",
        ),
        pytest.param(
            "127.0.0.1",
            SERVE_HEADERS | {"Tailscale-User-Login": "unmapped@tailnet.example"},
            id="unmapped-login",
        ),
    ],
)
async def test_F2_S2_refuses_untrusted_identity_headers(harness, peer, headers):
    app = create_tailscale_app(harness, identities=IDENTITIES, serve_marker=MARKER)
    async with app.router.lifespan_context(app), client(app, headers, peer) as caller:
        refused = await caller.post("/threads")
    assert refused.status_code in {401, 403}, refused.text


async def test_F2_S4_run_api_returns_only_the_mapped_tenants_runs(harness):
    app = create_tailscale_app(harness, identities=IDENTITIES, serve_marker=MARKER)
    api = API(harness, app, None)
    other_headers = SERVE_HEADERS | {"Tailscale-User-Login": "other@tailnet.example"}
    async with (
        app.router.lifespan_context(app),
        client(app, SERVE_HEADERS) as owner,
        client(app, other_headers) as other,
    ):
        own_thread, own_run, _ = await api.start(owner, "lead", "Owner's run")
        foreign_thread, foreign_run, _ = await api.start(
            other, "lead", "Other tenant's run"
        )
        assert [row["run_id"] for row in await api.runs(owner, own_thread)] == [own_run]
        assert [row["run_id"] for row in await api.runs(other, foreign_thread)] == [
            foreign_run
        ]
        denied = await owner.get(f"/threads/{foreign_thread}/runs")
        assert denied.status_code == 404
        assert foreign_run not in denied.text
    listings = [
        line for line in api.audit() if line.action == "GET /threads/{thread_id}/runs"
    ]
    assert {(line.who, line.tenant_id) for line in listings} == {
        ("alice", "acme"),
        ("alice", "other"),
    }
