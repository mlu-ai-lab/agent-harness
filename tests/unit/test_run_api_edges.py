"""#175 (S1, S2, ADR 0100): the run API's edges U59 leaves out."""

import asyncio

from tests.server import Gate
from tests.server_app import journey_harness
from tests.support import ScriptedModel, final

GREETER = {"greeter": "---\ndescription: Greets\n---\nYou greet.\n"}


async def held(api_client, tmp_path):
    gate = Gate()
    harness = journey_harness(tmp_path / "journey", hold=gate.hold)
    api = await api_client(harness=harness, auth="header")
    return api, api.client("alice", "acme"), gate


async def test_a_stream_of_a_running_run_follows_it_to_its_pause(api_client, tmp_path):
    api, client, gate = await held(api_client, tmp_path)
    thread, run, status = await api.start(client, "lead", "Publish")
    await asyncio.wait_for(gate.entered.wait(), 30)
    assert status == "running"
    [listed] = await api.runs(client, thread)
    assert listed["status"] == "running"

    following = asyncio.create_task(api.stream(client, thread, run))
    await asyncio.sleep(0.2)
    assert not following.done(), "a running run's stream stays open"
    gate.open()
    events = await asyncio.wait_for(following, 30)
    assert events[0].event == "RUN_STARTED"
    assert events[-1].data["outcome"]["type"] == "interrupt"
    assert (await api.runs(client, thread))[0]["status"] == "paused"


async def test_a_thread_with_a_running_or_paused_run_takes_no_other(
    api_client, tmp_path
):
    api, client, gate = await held(api_client, tmp_path)
    thread, run, _ = await api.start(client, "lead", "Publish")
    await asyncio.wait_for(gate.entered.wait(), 30)
    url = f"/threads/{thread}/runs"
    again = await client.post(url, json={"agent": "lead", "task": "Again"})
    assert again.status_code == 409, again.text
    early = await client.post(f"{url}/{run}/resume", json={"answers": {}})
    assert early.status_code == 409, early.text

    gate.open()
    await api.wait(client, thread, run, "paused")
    paused = await client.post(url, json={"agent": "lead", "task": "Again"})
    assert paused.status_code == 409, paused.text
    assert [r["run_id"] for r in await api.runs(client, thread)] == [run]


async def test_unknown_runs_are_404s_and_answers_count_once(api_client, tmp_path):
    api, client, gate = await held(api_client, tmp_path)
    gate.open()
    thread, run, _ = await api.start(client, "lead", "Publish")
    await api.wait(client, thread, run, "paused")
    missing = await client.get(f"/threads/{thread}/runs/nobody/stream")
    assert missing.status_code == 404
    other = await client.get(f"/threads/elsewhere/runs/{run}/stream")
    assert other.status_code == 404
    gone = await client.post(
        f"/threads/{thread}/runs/nobody/resume", json={"answers": {}}
    )
    assert gone.status_code == 404

    events = await api.stream(client, thread, run)
    [interrupt] = events[-1].data["outcome"]["interrupts"]
    good = {"approved": True, "args_hash": interrupt["metadata"]["args_hash"]}
    url = f"/threads/{thread}/runs/{run}/resume"
    for body in (
        {"answers": {}},  # nothing to apply
        {
            "answers": {interrupt["id"]: good},
            "resume": [
                {"interruptId": interrupt["id"], "status": "resolved", "payload": good}
            ],
        },
    ):
        answered = await client.post(url, json=body)
        assert answered.status_code == 422, (body, answered.text)
    assert (await api.runs(client, thread))[0]["status"] == "paused"

    answered = await client.post(
        url,
        json={
            "resume": [
                {"interruptId": interrupt["id"], "status": "resolved", "payload": good}
            ]
        },
    )
    assert answered.status_code == 200, answered.text
    assert (await api.wait(client, thread, run, "done", "stopped", "failed"))[
        "status"
    ] == "done"
    late = await client.post(url, json={"answers": {interrupt["id"]: good}})
    assert late.status_code == 409, "a finished run takes no answers"


async def test_a_finished_thread_starts_its_next_run(api_client):
    model = ScriptedModel({("llm:0",): final("hello")})
    api = await api_client(GREETER, model, auth="header")
    client = api.client("alice", "acme")
    thread = (await client.post("/threads")).json()["thread_id"]
    runs = []
    for task in ("Hi", "Hi again"):
        started = await client.post(
            f"/threads/{thread}/runs", json={"agent": "greeter", "task": task}
        )
        assert started.status_code == 200, started.text
        runs.append(started.json()["run_id"])
        await api.wait(client, thread, runs[-1], "done")
    listed = await api.runs(client, thread)
    assert [(r["run_id"], r["agent"], r["status"]) for r in listed] == [
        (runs[0], "greeter", "done"),
        (runs[1], "greeter", "done"),
    ]
    second = await api.stream(client, thread, runs[1])
    assert {e.data["runId"] for e in second if "runId" in e.data} == {f"{runs[1]}.0"}


async def test_input_and_cancel_target_the_named_run(api_client, tmp_path):
    api, client, gate = await held(api_client, tmp_path)
    thread, first, _ = await api.start(client, "lead", "Publish")
    gate.open()
    await api.wait(client, thread, first, "paused")
    first_url = f"/threads/{thread}/runs/{first}"
    cancelled = await client.post(f"{first_url}/cancel")
    assert cancelled.status_code == 200, cancelled.text
    stopped = await api.stream(client, thread, first)
    assert stopped[-1].data["result"]["error"] == "cancelled"

    started = await client.post(
        f"/threads/{thread}/runs", json={"agent": "lead", "task": "Publish again"}
    )
    assert started.status_code == 200, started.text
    second = started.json()["run_id"]
    await api.wait(client, thread, second, "paused")
    message = {"message": {"detail": "append this"}, "kind": "follow_up"}
    late = await client.post(f"{first_url}/input", json=message)
    assert late.status_code == 409, late.text
    repeated = await client.post(f"{first_url}/cancel")
    assert repeated.status_code == 200, repeated.text
    assert repeated.json() == {"run_id": first, "status": "stopped"}

    missing = f"/threads/{thread}/runs/unknown"
    assert (await client.post(f"{missing}/input", json=message)).status_code == 404
    assert (await client.post(f"{missing}/cancel")).status_code == 404
    second_url = f"/threads/{thread}/runs/{second}"
    invalid = await client.post(f"{second_url}/input", json=message | {"kind": "later"})
    assert invalid.status_code == 422, invalid.text
    queued = await client.post(f"{second_url}/input", json=message)
    assert queued.status_code == 200, queued.text
    assert [run["status"] for run in await api.runs(client, thread)] == [
        "stopped",
        "paused",
    ]

    controls = [
        (line.run_id, line.action.rsplit("/", 1)[-1], line.outcome, line.who)
        for line in api.audit("acme")
        if line.action.endswith(("/input", "/cancel"))
    ]
    assert controls == [
        (first, "cancel", "200", "alice"),
        (first, "input", "409", "alice"),
        (first, "cancel", "200", "alice"),
        ("unknown", "input", "404", "alice"),
        ("unknown", "cancel", "404", "alice"),
        (second, "input", "422", "alice"),
        (second, "input", "200", "alice"),
    ]
