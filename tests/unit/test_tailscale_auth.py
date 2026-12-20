"""The Tailscale adapter checks the peer and rejects ambiguous credentials."""

import httpx
import pytest

from kernel.ports import RunContext
from server.tailscale import create_tailscale_app
from tests.server import service_harness
from tests.support import ScriptedModel

LOGIN = "owner@example.test"
MARKER = "local-serve-token"
HEADERS = [("Tailscale-User-Login", LOGIN), ("Tailscale-Serve-Marker", MARKER)]


@pytest.mark.parametrize(
    ("peer", "headers", "status"),
    [
        ("::1", HEADERS, 204),
        ("192.0.2.10", [*HEADERS, ("X-Forwarded-For", "127.0.0.1")], 401),
        ("127.0.0.1", [*HEADERS, ("Tailscale-User-Login", LOGIN)], 401),
        ("127.0.0.1", [*HEADERS, ("Tailscale-Serve-Marker", MARKER)], 401),
    ],
)
async def test_serve_auth_session(tmp_path, peer, headers, status):
    harness = service_harness(
        tmp_path, {"lead": "---\ndescription: Test identity\n---\n"}, ScriptedModel({})
    )
    app = create_tailscale_app(
        harness,
        identities={LOGIN: RunContext(user_id="owner", tenant_id="home")},
        serve_marker=MARKER,
    )
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, client=(peer, 49000)),
            base_url="http://harness.test",
        ) as client,
    ):
        response = await client.get("/auth/session", headers=headers)
    assert response.status_code == status
    if status == 204:
        assert response.headers["Cache-Control"] == "no-store"
