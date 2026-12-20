import base64

from contract.run_input import MAX_IMAGE_BYTES
from server.app import WebhookSource
from tests.support import ScriptedModel, final

BODY_LIMIT_SETTING = "HARNESS_MAX_REQUEST_BODY_BYTES"
FILES = {"lead": "---\ndescription: Test agent\n---\nAnswer briefly."}


async def test_declared_oversize_is_rejected_before_reading(api_client, monkeypatch):
    monkeypatch.setenv(BODY_LIMIT_SETTING, "32")
    api = await api_client(FILES, ScriptedModel({}), auth="header")
    client = api.client()
    thread = (await client.post("/threads")).json()["thread_id"]

    async def unread_body():
        raise AssertionError("the app read an oversized fixed-length request")
        yield b""

    response = await client.post(
        f"/threads/{thread}/runs",
        headers={"Content-Length": "33"},
        content=unread_body(),
    )
    assert response.status_code == 413


async def test_streamed_json_is_bounded_before_parsing(api_client, monkeypatch):
    monkeypatch.setenv(BODY_LIMIT_SETTING, "32")
    api = await api_client(FILES, ScriptedModel({}), auth="header")
    client = api.client()
    thread = (await client.post("/threads")).json()["thread_id"]

    async def chunks(extra: bytes):
        yield b"{" + b" " * 15
        yield b" " * 16 + extra

    route = f"/threads/{thread}/runs"
    headers = {"Content-Type": "application/json"}
    at_limit = await client.post(route, headers=headers, content=chunks(b""))
    assert at_limit.status_code == 422  # The parser received the incomplete JSON.
    above_limit = await client.post(route, headers=headers, content=chunks(b" "))
    assert above_limit.status_code == 413


async def test_streamed_webhook_is_bounded_before_verification(api_client, monkeypatch):
    monkeypatch.setenv(BODY_LIMIT_SETTING, "32")
    api = await api_client(
        FILES,
        ScriptedModel({}),
        auth="header",
        webhooks={
            "example": WebhookSource(
                secret="unused", agent="lead", user_id="user", tenant_id="tenant"
            )
        },
    )

    def unexpected_verification(*args):
        raise AssertionError("signature verification saw an oversized request")

    monkeypatch.setattr("server.app.verify_webhook", unexpected_verification)

    async def chunks():
        yield b" " * 20
        yield b" " * 20

    response = await api.client().post("/webhooks/example", content=chunks())
    assert response.status_code == 413


async def test_default_limit_allows_full_inline_image(api_client, monkeypatch):
    monkeypatch.delenv(BODY_LIMIT_SETTING, raising=False)
    model = ScriptedModel({("llm:0",): final("picture received")})
    api = await api_client(FILES, model, auth="header")
    client = api.client()
    thread = (await client.post("/threads")).json()["thread_id"]
    png = b"\x89PNG\r\n\x1a\n".ljust(MAX_IMAGE_BYTES, b"\0")
    response = await client.post(
        f"/threads/{thread}/runs",
        json={
            "agent": "lead",
            "task": {
                "parts": [
                    {
                        "type": "image",
                        "media_type": "image/png",
                        "data": base64.b64encode(png).decode(),
                    }
                ]
            },
        },
    )
    assert response.status_code == 200, response.text
