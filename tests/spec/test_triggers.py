"""U68 (M2b, #181): triggers, an idempotent start route and webhooks (S5, S3).

Through `api_client` on both backends, with the test headers standing for the
caller (`HeaderAuth`), so the test needs no identity provider. Every run is one
model call to the scripted model, so the model's request count is how many runs
started, whichever route started them.
"""

import asyncio
import json
import time

import pytest

from tests.support import ScriptedModel, backends, final, stub_xfail
from tests.webhooks_kit import SECRET, headers

pytestmark = [
    pytest.mark.parametrize("tmp_stores", backends(None), indirect=True),
    stub_xfail("#181"),
]

FILES = {"report": "---\ndescription: Reports\n---\nWrite the report.\n"}


def model():
    return ScriptedModel({("llm:0",): final("reported")})


async def new_thread(client):
    made = await client.post("/threads")
    assert made.status_code == 200, made.text
    return made.json()["thread_id"]


async def start(client, thread, key, task="Daily report"):
    return await client.post(
        f"/threads/{thread}/runs",
        json={"agent": "report", "task": task},
        headers={"Idempotency-Key": key},
    )


async def test_U68_one_idempotency_key_starts_one_run(api_client):
    scripted = model()
    api = await api_client(FILES, scripted, auth="header")
    alice, bob = api.client("alice", "acme"), api.client("bob", "globex")

    thread = await new_thread(alice)  # a schedule fired twice, one after the other
    first = await start(alice, thread, "daily-2026-12-17")
    again = await start(alice, thread, "daily-2026-12-17")
    assert first.status_code == again.status_code == 200, (first.text, again.text)
    run = first.json()["run_id"]
    assert again.json()["run_id"] == run
    await api.wait(alice, thread, run, "done")
    assert [r["run_id"] for r in await api.runs(alice, thread)] == [run]

    other = await start(alice, thread, "daily-2026-12-17", task="Another report")
    assert other.status_code == 422  # the same key with another body

    racing = await new_thread(alice)  # and twice at once
    both = await asyncio.gather(
        start(alice, racing, "daily-2026-12-18"),
        start(alice, racing, "daily-2026-12-18"),
    )
    assert [r.status_code for r in both] == [200, 200], [r.text for r in both]
    assert both[0].json()["run_id"] == both[1].json()["run_id"]
    await api.wait(alice, racing, both[0].json()["run_id"], "done")
    assert len(await api.runs(alice, racing)) == 1

    theirs = await new_thread(bob)  # keys are scoped by tenant
    elsewhere = await start(bob, theirs, "daily-2026-12-17")
    assert elsewhere.status_code == 200, elsewhere.text
    assert elsewhere.json()["run_id"] != run
    await api.wait(bob, theirs, elsewhere.json()["run_id"], "done")
    assert len(scripted.requests) == 3  # three runs: one per key and tenant


async def test_U68_a_signed_webhook_starts_its_run_once(api_client):
    from server.app import WebhookSource

    scripted = model()
    source = WebhookSource(
        secret=SECRET, agent="report", user_id="bot", tenant_id="acme"
    )
    api = await api_client(FILES, scripted, auth="header", webhooks={"ci": source})
    sender, alice = api.anonymous(), api.client("alice", "acme")
    body = json.dumps({"build": 7, "status": "green"}).encode()
    now = int(time.time())

    delivered = await sender.post(
        "/webhooks/ci", content=body, headers=headers(SECRET, "msg_7", now, body)
    )
    assert delivered.status_code == 200, delivered.text
    thread, run = delivered.json()["thread_id"], delivered.json()["run_id"]
    listed = await api.wait(alice, thread, run, "done")  # the source's tenant's run
    assert listed["agent"] == "report"
    assert len(scripted.requests) == 1

    unsigned = headers(SECRET, "msg_10", now, body)
    del unsigned["webhook-signature"]
    refused = [
        headers("whsec_" + "B" * 32, "msg_8", now, body),  # a bad signature
        headers(SECRET, "msg_9", now - 600, body),  # a stale timestamp
        unsigned,  # no signature at all
    ]
    for given in refused:
        response = await sender.post("/webhooks/ci", content=body, headers=given)
        assert response.status_code == 401, (given, response.text)

    resent = headers(SECRET, "msg_7", now + 30, body)  # redelivered, signed anew
    again = await sender.post("/webhooks/ci", content=body, headers=resent)
    assert again.status_code == 200, again.text
    assert (again.json()["thread_id"], again.json()["run_id"]) == (thread, run)

    unknown = await sender.post(
        "/webhooks/nobody", content=body, headers=headers(SECRET, "msg_11", now, body)
    )
    assert unknown.status_code == 404
    await asyncio.sleep(0.5)  # time for any run a refused delivery started
    assert len(scripted.requests) == 1  # nothing else started
    assert [r["run_id"] for r in await api.runs(alice, thread)] == [run]
