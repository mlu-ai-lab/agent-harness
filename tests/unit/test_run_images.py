import base64
from contextlib import closing
from pathlib import Path

import pytest

from contract.messages import ImagePart, Msg
from tests.support import ScriptedModel, backends, final

PNG = Path(__file__).resolve().parents[2] / "evals/repo_qa/screenshots/ledger.png"
FILES = {
    "lead": "---\ndescription: Look at the attached screenshot\n---\nAnswer briefly."
}
QUESTION = {"type": "text", "text": "Which tool is pictured?"}


def body(image):
    return {"agent": "lead", "task": {"role": "user", "parts": [QUESTION, image]}}


@pytest.mark.parametrize("tmp_stores", backends(None), indirect=True)
@pytest.mark.parametrize("source", ["url", "data"])
async def test_api_saves_user_image_per_tenant_and_replays(
    api_client, tmp_stores, source
):
    value = (
        "https://example.com/screenshot.png"
        if source == "url"
        else base64.b64encode(PNG.read_bytes()).decode()
    )
    image = {"type": "image", "media_type": "image/png", source: value}
    model = ScriptedModel({("llm:0",): final("read_source")})
    api = await api_client(FILES, model, auth="header")
    alice = api.client(tenant="acme")
    other = api.client(tenant="other")
    thread = (await alice.post("/threads")).json()["thread_id"]
    route = f"/threads/{thread}/runs"
    assert (await other.post(route, json=body(image))).status_code == 404
    headers = {"Idempotency-Key": "image-question"}
    response = await alice.post(route, json=body(image), headers=headers)
    assert response.status_code == 200, response.text
    run = response.json()["run_id"]
    duplicate = await alice.post(route, json=body(image), headers=headers)
    assert duplicate.json()["run_id"] == run
    changed = await alice.post(
        route,
        json=body(
            {
                "type": "image",
                "media_type": "image/png",
                "url": "https://example.org/different.png",
            }
        ),
        headers=headers,
    )
    assert changed.status_code == 422
    await alice.get(f"{route}/{run}/stream")
    assert len(model.requests) == 1
    seen = Msg.model_validate(model.requests[0].messages[1])
    assert seen.parts[1] == ImagePart.model_validate(image)
    record = api.harness.record(run)
    assert record.tenant_id == "acme"
    assert Msg.model_validate(record.input) == seen
    replay = await api.harness.replay(run)
    assert replay.first_divergence is None and replay.result.answer == "read_source"


@pytest.mark.parametrize(
    ("source", "media_type", "detail"),
    [
        ({"data": "%%%"}, "image/png", "base64"),
        ({"data": "AAAA"}, "image/svg+xml", "supported"),
        ({"data": "A" * (7 * 1024 * 1024)}, "image/png", "5 MiB"),
        ({"url": "file:///etc/hosts"}, "image/png", "HTTPS"),
    ],
)
async def test_api_rejects_invalid_initial_image(
    api_client, source, media_type, detail
):
    model = ScriptedModel({})
    api = await api_client(FILES, model, auth="header")
    client = api.client()
    thread = (await client.post("/threads")).json()["thread_id"]
    response = await client.post(
        f"/threads/{thread}/runs",
        json=body({"type": "image", "media_type": media_type, **source}),
    )
    assert response.status_code == 422
    assert detail in response.text
    assert not model.requests


def crash_in_image_call(home, image):
    import asyncio
    import os

    from agents.harness import Harness
    from contract.run_input import attach_images

    def crash(request):
        message = Msg.model_validate(request.messages[1])
        assert message.parts[0].text == QUESTION["text"]
        assert isinstance(message.parts[1], ImagePart)
        os._exit(9)

    with closing(
        Harness.from_dir(
            home / "agents",
            model=ScriptedModel({("llm:0",): crash}),
            home=home,
            runtime="langgraph",
        )
    ) as harness:
        asyncio.run(
            harness.run(
                "lead", attach_images(QUESTION["text"], (image,)), thread="images"
            )
        )


@pytest.mark.crash
async def test_resume_reads_image_from_checkpoint_after_process_death(tmp_path):
    from multiprocessing import get_context

    from agents.harness import Harness

    agents = tmp_path / "agents"
    agents.mkdir()
    (agents / "lead.md").write_text(FILES["lead"])
    image = tmp_path / "screen.png"
    image.write_bytes(PNG.read_bytes())
    child = get_context("spawn").Process(
        target=crash_in_image_call, args=(tmp_path, image)
    )
    child.start()
    try:
        child.join(timeout=30)
        assert child.exitcode == 9
    finally:
        if child.is_alive():
            child.kill()
            child.join()
        child.close()
    image.unlink()

    model = ScriptedModel({("llm:0",): final("read_source")})
    with closing(
        Harness.from_dir(agents, model=model, home=tmp_path, runtime="langgraph")
    ) as harness:
        resumed = await harness.resume("images", {})
        assert resumed.result.answer == "read_source"
        message = Msg.model_validate(model.requests[0].messages[1])
        assert message.parts[1] == ImagePart(
            media_type="image/png", data=base64.b64encode(PNG.read_bytes()).decode()
        )
        replay = await harness.replay(resumed.run_id)
        assert replay.first_divergence is None
