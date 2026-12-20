"""Queue admission through the HTTP producer, with no local consumer."""

import asyncio
import json
import time

import pytest

from tests.server import parse_sse
from tests.support import ScriptedModel, backends, final
from tests.webhooks_kit import SECRET, headers

pytestmark = pytest.mark.parametrize("tmp_stores", backends(None)[1:], indirect=True)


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


async def test_keyed_start_survives_response_loss_before_the_worker_starts(
    api_client, monkeypatch
):
    from server.worker import Worker

    monkeypatch.setenv("HARNESS_CODE_VERSION", "test-release")
    api = await api_client(FILES, model(), auth="header")
    alice = api.client("alice", "acme")
    thread = await new_thread(alice)
    post = await start(alice, thread, "daily")
    assert post.status_code == 200, post.text
    assert post.json()["status"] == "queued"
    run = post.json()["run_id"]
    host = api.harness.host
    assert not api.harness.outbox.thread(thread)
    assert host.backend.start_keys.get("acme", "start:daily").run_id == run

    repeat = await start(alice, thread, "daily")
    assert repeat.json() == post.json()
    assert (await start(alice, thread, "daily", "Other task")).status_code == 422
    assert (await start(alice, thread, "other-key")).status_code == 409
    assert await api.runs(alice, thread) == [
        {"thread_id": thread, "run_id": run, "agent": "report", "status": "queued"}
    ]
    url = f"/threads/{thread}/runs/{run}/stream"
    assert (await api.client("bob", "globex").get(url)).status_code == 404

    response = asyncio.create_task(alice.get(url))
    await asyncio.sleep(0.1)
    assert not response.done()
    await asyncio.wait_for(
        Worker(host, host.backend.leases, code_version="test-release").serve(
            drain=True
        ),
        15,
    )
    streamed = await asyncio.wait_for(response, 10)
    assert streamed.status_code == 200
    types = [event.event for event in parse_sse(streamed.text)]
    assert types[0] == "RUN_STARTED"
    assert types[-1] == "RUN_FINISHED"
    await api.wait(alice, thread, run, "done")


async def test_webhook_repeats_before_worker_writes_an_event(api_client, monkeypatch):
    from server.app import WebhookSource

    monkeypatch.setenv("HARNESS_CODE_VERSION", "test-release")
    source = WebhookSource(
        secret=SECRET, agent="report", user_id="bot", tenant_id="acme"
    )
    api = await api_client(FILES, model(), auth="header", webhooks={"ci": source})
    sender = api.anonymous()
    body = json.dumps({"build": 7}).encode()
    delivery = headers(SECRET, "build-7", int(time.time()), body)
    first, second = await asyncio.gather(
        sender.post("/webhooks/ci", content=body, headers=delivery),
        sender.post("/webhooks/ci", content=body, headers=delivery),
    )
    assert first.status_code == second.status_code == 200
    assert first.json() == second.json()
    assert first.json()["status"] == "queued"
    assert not api.harness.outbox.thread(first.json()["thread_id"])


async def test_pause_answer_queues_the_same_run_for_its_release(
    api_client, tmp_path, tmp_stores, monkeypatch
):
    from server.worker import Worker
    from tests.contract.test_leases import gated_harness

    monkeypatch.setenv("HARNESS_CODE_VERSION", "test-release")
    harness = gated_harness(tmp_path, tmp_stores.database)
    api = await api_client(harness=harness, auth="header")
    alice = api.client("alice", "acme")
    thread = await new_thread(alice)
    start = await alice.post(
        f"/threads/{thread}/runs", json={"agent": "gated", "task": "Publish"}
    )
    assert start.status_code == 200, start.text
    run = start.json()["run_id"]
    store = harness.host.backend.leases
    worker = Worker(harness.host, store, code_version="test-release")
    await asyncio.wait_for(worker.serve(drain=True), 15)

    url = f"/threads/{thread}/runs/{run}"
    stream = await alice.get(f"{url}/stream")
    [question] = parse_sse(stream.text)[-1].data["outcome"]["interrupts"]
    body = {
        "answers": {
            question["id"]: {
                "approved": True,
                "args_hash": question["metadata"]["args_hash"],
            }
        }
    }
    with store.worker_session("other-release"):
        refused = await alice.post(f"{url}/resume", json=body)
    assert refused.status_code == 409, refused.text
    assert "No eligible worker" in refused.text

    with store.worker_session("test-release"):
        answered = await alice.post(f"{url}/resume", json=body)
    assert answered.status_code == 200, answered.text
    assert answered.json() == {"run_id": run, "status": "queued"}
    assert store.claim("mismatched", code_version="other-release", ttl_s=10) is None
    await asyncio.wait_for(worker.serve(drain=True), 15)
    await api.wait(alice, thread, run, "done")
