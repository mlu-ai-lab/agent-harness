"""Notification composition and recipient selection through the run API."""

import asyncio

import pytest

from tests.f2_notifications import (
    AGENT_FILES,
    ALL_ENABLED,
    DEVICE,
    FakeSender,
    publish,
    register,
    run_event,
    scripted_model,
)
from tests.support import backends


@pytest.mark.parametrize("tmp_stores", backends(None), indirect=True)
async def test_serving_app_delivers_new_events_to_the_run_requester(
    api_client, tmp_path
):
    sender = FakeSender(tmp_path / "sends.jsonl")
    api = await api_client(
        AGENT_FILES,
        scripted_model(),
        tools=[publish],
        app_options={"notification_sender": sender, "notification_types": ALL_ENABLED},
    )
    owner, colleague = api.client(), api.client("bob", "acme")
    await run_event(api, owner, "finished")
    assert (await register(owner)).is_success
    assert (await register(colleague, "bb" * 32)).is_success

    thread = (await owner.post("/threads")).json()["thread_id"]
    response = await colleague.post(
        f"/threads/{thread}/runs", json={"agent": "lead", "task": "Scenario finished"}
    )
    assert response.is_success
    run = response.json()["run_id"]
    await api.wait(colleague, thread, run, "done")

    async with asyncio.timeout(8):
        while not sender.sends():
            await asyncio.sleep(0.05)

    assert [(item["run_id"], item["device_token"]) for item in sender.sends()] == [
        (run, "bb" * 32)
    ]
    # Re-registering the same device should keep its existing delivery boundary.
    assert (await register(owner, DEVICE)).is_success
    own_run = await run_event(api, owner, "finished")
    async with asyncio.timeout(8):
        while len(sender.sends()) < 2:
            await asyncio.sleep(0.05)
    assert sender.sends()[1]["run_id"] == own_run
    assert sender.sends()[1]["device_token"] == DEVICE
