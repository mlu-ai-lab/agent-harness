"""U83–U86: durable frontend tools through the authenticated run API (#412)."""

import asyncio
import json

import pytest

from server.client_tools import ClientToolsPendingImplementation
from tests.f1 import (
    ACT_SCHEMA,
    AppSession,
    agent_files,
    client_model,
    client_tool_actions,
    lookup,
    offer,
    shown_result,
    tool_results,
    wire_call,
)

pending = pytest.mark.xfail(
    strict=True, raises=ClientToolsPendingImplementation, reason="#412"
)


@pytest.fixture
async def app_sessions(api_client, fake_clock):
    async def build(name=None, **settings):
        model = client_model(name)
        api = await api_client(
            agent_files(**settings),
            model,
            tools=[lookup],
            app_options={"client_tool_clock": fake_clock},
        )
        apps = [AppSession(api.client(), name) for name in ("first", "second")]
        return api, model, apps

    return build


async def admit(app, *tools):
    created = await app.http.post("/threads")
    created.raise_for_status()
    thread = created.json()["thread_id"]
    listing = f"/threads/{thread}/runs"
    response = await app.start(listing, list(tools))
    response.raise_for_status()
    run = response.json()["run_id"]
    return thread, run, f"{listing}/{run}"


@pending
@pytest.mark.parametrize(
    "case",
    [
        "intersection",
        "omitted",
        "no allowlist",
        "malformed",
        "bad schema",
        "collision",
        "duplicate",
    ],
)
async def test_U83_only_admitted_tool_offers_reach_the_model(app_sessions, case):
    api, model, (app, _) = await app_sessions(declared=case != "no allowlist")
    tools = {
        "intersection": [offer("snapshot"), offer("unlisted")],
        "omitted": [],
        "no allowlist": [offer("snapshot")],
        "malformed": [{"description": "Read the page"}],
        "bad schema": [
            offer("snapshot", {"type": "definitely-not-a-json-schema-type"})
        ],
        "collision": [offer("lookup")],
        "duplicate": [offer("snapshot"), offer("snapshot")],
    }[case]
    made = await app.http.post("/threads")
    made.raise_for_status()
    thread = made.json()["thread_id"]
    response = await app.start(f"/threads/{thread}/runs", tools)
    if case in {"malformed", "bad schema", "collision", "duplicate"}:
        assert response.status_code == 422
        assert await api.runs(app.http, thread) == []
        assert model.requests == []
        return
    response.raise_for_status()
    await api.wait(app.http, thread, response.json()["run_id"], "done")
    [request] = model.requests
    expected = {"lookup", "final_answer"}
    if case == "intersection":
        expected.add("snapshot")
    assert {tool.name for tool in request.tools} == expected
    if case == "omitted":
        other, run, _ = await api.start(app.http, "lead", "Check without a tools field")
        await api.wait(app.http, other, run, "done")
        assert {tool.name for tool in model.requests[-1].tools} == expected


@pending
@pytest.mark.parametrize("outcome", ["answer race", "client failure"])
async def test_U84_reply_race_resumes_same_run_once(app_sessions, outcome):
    api, model, (first, second) = await app_sessions("snapshot")
    thread, run, url = await admit(first, offer("snapshot"))
    await api.wait(first.http, thread, run, "paused")
    events = await first.pending(thread, run)
    call_id = wire_call(events, "snapshot")
    assert events[-1].event == "RUN_FINISHED"
    assert events[-1].data["outcome"]["type"] == "success"
    assert events[-1].data["outcome"]["pendingToolCallIds"] == [call_id]
    assert not [
        e
        for e in events
        if e.event == "TOOL_CALL_RESULT" and e.data["toolCallId"] == call_id
    ]

    foreign = AppSession(api.client("mallory", "other"), "foreign")
    same_tenant = AppSession(api.client("mallory", "acme"), "same-tenant")
    assert (await foreign.reply(url, call_id, "foreign")).status_code == 404
    assert (await same_tenant.reply(url, call_id, "different principal")).is_error
    assert (await second.reply(url, "stale-call", "stale")).is_error
    invalid = await second.http.post(
        url + "/resume", json={"messages": [{"role": "tool", "toolCallId": call_id}]}
    )
    assert invalid.status_code == 422
    await api.wait(first.http, thread, run, "paused")
    assert len(model.requests) == 1
    assert wire_call(await second.pending(thread, run), "snapshot") == call_id

    answers = ["FIRST_CLIENT_RESULT", "SECOND_CLIENT_RESULT"]
    if outcome == "answer race":
        replies = await asyncio.gather(
            first.reply(url, call_id, answers[0]),
            second.reply(url, call_id, answers[1]),
        )
    else:
        replies = [await first.reply(url, call_id, "", error="COMPONENT_UNAVAILABLE")]
        answers = ["COMPONENT_UNAVAILABLE"]
    await api.wait(first.http, thread, run, "done")
    assert len(model.requests) == 2
    [result] = tool_results(api.harness, run, "snapshot")
    [winner] = [value for value in answers if value in shown_result(model)]
    assert winner in json.dumps(result)
    assert any(reply.is_success and reply.json()["run_id"] == run for reply in replies)
    for app in (first, second):
        await app.reply(url, call_id, "LATE_CLIENT_RESULT")
    assert tool_results(api.harness, run, "snapshot") == [result]
    assert len(model.requests) == 2


@pending
@pytest.mark.parametrize("timeout", [None, 5])
@pytest.mark.parametrize("race", [False, True])
async def test_U85_client_tool_deadline_without_a_stream(
    app_sessions, fake_clock, timeout, race
):
    api, model, (app, _) = await app_sessions("snapshot", timeout=timeout)
    thread, run, url = await admit(app, offer("snapshot"))
    await api.wait(app.http, thread, run, "paused")
    call_id = wire_call(await app.pending(thread, run), "snapshot") if race else None
    fake_clock.advance((600 if timeout is None else timeout) - 1)
    [waiting] = await api.runs(app.http, thread)
    assert waiting["status"] == "paused"
    assert len(model.requests) == 1

    async def expire():
        fake_clock.advance(1)
        return await api.wait(app.http, thread, run, "done")

    if race:
        await asyncio.gather(expire(), app.reply(url, call_id, "CLIENT_AT_EXPIRY"))
    else:
        await expire()
    [result] = tool_results(api.harness, run, "snapshot")
    shown = shown_result(model).lower()
    outcomes = [
        value for value in ("app unavailable", "client_at_expiry") if value in shown
    ]
    assert len(outcomes) == 1
    assert outcomes[0] in json.dumps(result).lower()
    assert race or outcomes == ["app unavailable"]
    assert len(model.requests) == 2


@pending
@pytest.mark.parametrize("approval", [None, "approve", "deny"])
async def test_U86_only_one_app_can_execute_the_exact_approved_act(
    app_sessions, approval
):
    api, model, apps = await app_sessions("act", approval=True if approval else None)
    first, second = apps
    thread, run, url = await admit(first, offer("act", ACT_SCHEMA))
    await api.wait(first.http, thread, run, "paused")
    events = await first.pending(thread, run)
    call_id = wire_call(events, "act")
    cursor = events[-1].id
    if approval:
        [interrupt] = events[-1].data["outcome"]["interrupts"]
        metadata = interrupt["metadata"]
        assert metadata["args"] == {"target": "report"}
        assert not client_tool_actions(events, call_id)
        stale = {"approved": True, "args_hash": "wrong-arguments", "approver": "alice"}
        await first.http.post(
            url + "/resume", json={"answers": {interrupt["id"]: stale}}
        )
        await api.wait(first.http, thread, run, "paused")
        events = await first.pending(thread, run)
        assert not client_tool_actions(events, call_id)
        [interrupt] = events[-1].data["outcome"]["interrupts"]
        decision = {
            "approved": approval == "approve",
            "args_hash": interrupt["metadata"]["args_hash"],
            "approver": "alice",
        }
        (
            await first.http.post(
                url + "/resume", json={"answers": {interrupt["id"]: decision}}
            )
        ).raise_for_status()
        cursor = events[-1].id

    if approval == "deny":
        await api.wait(first.http, thread, run, "done")
        assert not client_tool_actions(await first.pending(thread, run), call_id)
        assert "denied" in shown_result(model)
        return

    # Both apps see the pending call; only the reservation holder may act.
    streams = await asyncio.gather(*(app.pending(thread, run) for app in apps))
    grants = {
        grant["sessionId"]
        for stream in streams
        for grant in client_tool_actions(
            [e for e in stream if not approval or e.id > cursor], call_id
        )
    }
    [holder] = [app for app in apps if app.session_id in grants]
    other = second if holder is first else first
    assert (await other.reply(url, call_id, "unauthorised act")).is_error
    holder.executions.append(call_id)
    (await holder.reply(url, call_id, "ACT_COMPLETED")).raise_for_status()
    await api.wait(first.http, thread, run, "done")
    assert [call for app in apps for call in app.executions] == [call_id]
    assert "ACT_COMPLETED" in shown_result(model)
