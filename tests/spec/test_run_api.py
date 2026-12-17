"""U59 (M2a, #175): the run API and its SSE stream (S1, S2, C5, ADR 0082).

The app is `server.app.create_app` over a LangGraph Harness, driven in process
with `api_client` on both backends. These tests trust the kit's test headers
(`HeaderAuth`), so they need no identity provider (S3 is U62's). A stream ends
at a pause or the run's end; "dropping" it keeps a prefix, and the reconnect
sends the last id the client saw as `Last-Event-ID`.
"""

import pytest

from agents.tools import tool
from runtimes.wiring import Backend
from tests.support import (
    ScriptedModel,
    backends,
    check_stream,
    final,
    response,
    stub_xfail,
)

LEAD = """---
description: Publishes a metrics report
tools: [lookup, publish]
---
You look a metric up and publish it.
"""
FILES = {"lead": LEAD}


@tool
def lookup(metric: str) -> str:
    """Look a metric up."""
    return f"{metric} +4%"


@tool(risk="write", approval=True)
def publish(text: str) -> str:
    """Publish a report."""
    return "published"


def script():
    return {
        ("llm:0",): response(
            "Looking it up.", calls=[("c0", "lookup", {"metric": "signups"})]
        ),
        ("llm:1",): response(calls=[("c1", "publish", {"text": "signups +4%"})]),
        ("llm:2",): final("published"),
    }


async def paused_run(api):
    client = api.client("alice", "acme")
    thread, run, status = await api.start(client, "lead", "Publish the signups report")
    assert status in ("running", "paused")
    await api.wait(client, thread, run, "paused")
    return client, thread, run


def interrupt_of(events):
    last = events[-1]
    assert (last.event, last.data["type"]) == ("RUN_FINISHED", "RUN_FINISHED")
    assert last.data["outcome"]["type"] == "interrupt"
    [interrupt] = last.data["outcome"]["interrupts"]
    return interrupt


@stub_xfail("#175")
@pytest.mark.parametrize("tmp_stores", backends(None), indirect=True)
async def test_U59_a_run_streams_its_outbox_as_sse_across_a_pause(api_client):
    api = await api_client(
        FILES, ScriptedModel(script()), auth="header", tools=[lookup, publish]
    )
    client, thread, run = await paused_run(api)

    [listed] = await api.runs(client, thread)
    assert (listed["run_id"], listed["agent"], listed["status"]) == (
        run,
        "lead",
        "paused",
    )

    first = await api.stream(client, thread, run)
    ids = [e.id for e in first]
    assert ids == sorted(set(ids)), "ids grow and never repeat"
    for event in first:  # each id is the event's outbox sequence number
        assert event.data == api.outbox_event(event.id)
        assert event.event == event.data["type"]
    assert first[0].event == "RUN_STARTED"
    interrupt = interrupt_of(first)
    assert interrupt["metadata"]["tool"] == "publish"
    assert interrupt["metadata"]["args"] == {"text": "signups +4%"}

    # A client that kept only a prefix gets the rest, once.
    kept = first[:3]
    rest = await api.stream(client, thread, run, last_event_id=kept[-1].id)
    assert rest == first[3:]

    # The pause is answered with an AG-UI ResumeEntry; the body's approver is ignored.
    entry = {
        "interruptId": interrupt["id"],
        "status": "resolved",
        "payload": {
            "approved": True,
            "args_hash": interrupt["metadata"]["args_hash"],
            "approver": "someone-else",
        },
    }
    resumed = await client.post(
        f"/threads/{thread}/runs/{run}/resume", json={"resume": [entry]}
    )
    assert resumed.status_code == 200, resumed.text
    assert resumed.json()["run_id"] == run
    done = await api.wait(client, thread, run, "done", "stopped", "failed")
    assert done["status"] == "done"

    later = await api.stream(client, thread, run, last_event_id=first[-1].id)
    assert later, "the resumed segment's events"
    assert min(e.id for e in later) > first[-1].id
    assert later[0].event == "RUN_STARTED" and later[0].data["runId"].endswith(".1")
    assert later[-1].data["outcome"]["type"] == "success"

    # From the start, the whole run: every event exactly once, in order.
    whole = await api.stream(client, thread, run)
    assert whole == first + later
    check_stream([e.data for e in whole], finished=2)

    [decided] = Backend(api.database).recordings.decisions(run)
    assert decided.decision is not None and decided.decision.approved
    assert decided.decision.approver == "alice"  # the caller, never the body


@stub_xfail("#175")
@pytest.mark.parametrize("tmp_stores", backends(None), indirect=True)
async def test_U59_an_invalid_answer_is_a_422_and_the_question_stays_open(api_client):
    model = ScriptedModel(script())
    api = await api_client(FILES, model, auth="header", tools=[lookup, publish])
    client, thread, run = await paused_run(api)
    first = await api.stream(client, thread, run)
    interrupt = interrupt_of(first)
    url = f"/threads/{thread}/runs/{run}/resume"
    good = {"approved": True, "args_hash": interrupt["metadata"]["args_hash"]}

    invalid = [
        {"answers": {interrupt["id"]: {"approved": "maybe"}}},  # not a Decision
        {"answers": {"tool:9.9/ask:0": good}},  # not open in the pause
        {
            "resume": [
                {"interruptId": "tool:9.9/ask:0", "status": "resolved", "payload": good}
            ]
        },
        {
            "resume": [
                {"interruptId": interrupt["id"], "status": "resolved", "payload": {}}
            ]
        },
    ]
    for body in invalid:
        answered = await client.post(url, json=body)
        assert answered.status_code == 422, (body, answered.text)
        [listed] = await api.runs(client, thread)
        assert listed["status"] == "paused", body
        assert await api.stream(client, thread, run, last_event_id=first[-1].id) == []
    assert len(model.requests) == 2, "nothing ran after the pause"

    answered = await client.post(url, json={"answers": {interrupt["id"]: good}})
    assert answered.status_code == 200, answered.text
    assert (await api.wait(client, thread, run, *("done", "stopped", "failed")))[
        "status"
    ] == "done"


@stub_xfail("#175")
async def test_U59_threads_and_runs_are_created_and_listed(api_client):
    model = ScriptedModel({("llm:0",): final("hello")})
    api = await api_client(
        {"greeter": "---\ndescription: Greets\n---\nYou greet.\n"}, model, auth="header"
    )
    client = api.client("alice", "acme")
    made = await client.post("/threads")
    assert made.status_code == 200
    thread = made.json()["thread_id"]
    assert await api.runs(client, thread) == []
    started = await client.post(
        f"/threads/{thread}/runs", json={"agent": "greeter", "task": "Hi"}
    )
    assert started.status_code == 200
    run = started.json()["run_id"]
    assert started.json()["status"] in ("running", "done")
    done = await api.wait(client, thread, run, "done")
    assert done["agent"] == "greeter"
    unknown = await client.post(
        f"/threads/{thread}/runs", json={"agent": "nobody", "task": "Hi"}
    )
    assert unknown.status_code == 422
    assert [r["run_id"] for r in await api.runs(client, thread)] == [run]
