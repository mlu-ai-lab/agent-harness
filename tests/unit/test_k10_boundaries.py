"""K10 recovery and run isolation at the Host and store boundaries."""

import asyncio
from decimal import Decimal

import pytest

from agents.harness import Harness
from features.spend import SpendLimits
from kernel.effects import Usage
from kernel.ports import Finished, NoActiveRun, Paused
from runtimes.langgraph import LangGraphHost
from runtimes.wiring import Backend
from tests.blocks import agent_files, seen
from tests.server import Gate, service_harness
from tests.spec.test_ask_user import build as build_asking
from tests.spec.test_ask_user import pause_script
from tests.spec.test_mid_run_input import LEAD, GatedModel
from tests.spec.test_spend_limits import (
    ALICE,
    LIMITS,
    spend_harness,
    spend_question,
    tallies,
    tally_tool,
)
from tests.spec.test_spend_limits import (
    LEAD as COUNT_AGENT,
)
from tests.support import PRICE, ScriptedModel, backends, final, run_scope


async def test_steer_during_the_last_model_call_gets_a_model_turn(tmp_path):
    held = Gate()
    model = GatedModel(
        {("llm:0",): final("first"), ("llm:1",): final("corrected")},
        gates={("llm:0",): held},
    )
    harness = service_harness(
        tmp_path,
        {
            "lead": LEAD.replace(
                "tools: [lookup, step_a, step_b, fire, publish]\n", ""
            ).replace("delegates: [helper]\n", "")
        },
        model,
    )
    run = asyncio.create_task(harness.run("lead", "Report", thread="t"))
    try:
        await asyncio.wait_for(held.entered.wait(), 5)
        await harness.host.send_input("t", {"correct": "total"}, kind="steer")
    finally:
        held.open()
        finished = await asyncio.wait_for(run, 10)
    assert isinstance(finished, Finished)
    assert finished.result.answer == "corrected"
    assert "total" in seen(model.requests[1])
    with pytest.raises(NoActiveRun):
        await harness.host.send_input("t", "too late", kind="follow_up")


async def test_cancelled_first_capped_call_charges_remaining_and_replays(tmp_path):
    held = Gate()
    model = GatedModel({("llm:0",): final("never")}, gates={("llm:0",): held})
    h = service_harness(
        tmp_path, {"lead": "---\ndescription: Reports\n---\nReport."}, model
    )
    run = asyncio.create_task(h.run("lead", "Report", thread="t", max_cost_usd=0.1))
    try:
        await asyncio.wait_for(held.entered.wait(), 5)
        # A newly opened host can cancel the active execution through the store.
        other = LangGraphHost(
            h.registry, model=model, tools=h.tool_port, database=h.database
        )
        await other.cancel("t")
        status = await asyncio.wait_for(run, 5)
    finally:
        held.open()
        await asyncio.gather(run, return_exceptions=True)
    assert isinstance(status, Finished)
    assert (status.result.status, status.result.error) == ("stopped", "cancelled")
    assert status.result.usage.cost_usd == Decimal("0.1")
    replay = await h.replay(status.run_id)
    assert replay.first_divergence is None and replay.live_calls == 0
    assert replay.result == status.result


async def test_cancelling_a_mixed_pause_denies_approval_and_questions(tmp_path):
    model = ScriptedModel(pause_script())
    h = build_asking(tmp_path, model)
    paused = await h.run("lead", "Plan", thread="t")
    assert isinstance(paused, Paused)
    await h.host.cancel("t")
    backend = Backend(h.database)
    records = backend.recordings.decisions(paused.run_id)
    assert len(records) == 3
    denied = [entry.decision for entry in records if entry.decision is not None]
    assert len(denied) == 1 and not denied[0].approved
    assert all(
        entry.stale == "cancelled" for entry in records if entry.decision is None
    )
    assert len(model.requests) == 2
    replay = await h.replay(paused.run_id)
    assert replay.result is not None and replay.result.error == "cancelled"
    assert replay.first_divergence is None and replay.live_calls == 0


@pytest.mark.parametrize("tmp_stores", backends(None), indirect=True)
def test_finish_serializes_with_send_and_keeps_the_final_read(tmp_stores):
    backend = Backend(tmp_stores.database)
    backend.owners.claim("t", tenant_id="tenant-a", user_id="alice")
    inbox = backend.inbox
    inbox.begin("t", "r", None)
    kinds = frozenset({"steer", "follow_up"})
    inbox.send("t", "r", "follow_up", "before finish")
    first = run_scope("inbox:1", thread="t", run="r")
    last = run_scope("inbox:2", thread="t", run="r")
    assert inbox.boundary(first, kinds, finish=True, now=0).messages == [
        "before finish"
    ]
    assert inbox.boundary(last, kinds, finish=True, now=0).messages == []
    with pytest.raises(NoActiveRun):
        inbox.send("t", "r", "steer", "after finish")
    recorded = backend.recordings.boundaries("t", "r")
    assert recorded[first.path].messages == ["before finish"]
    assert recorded[last.path].messages == []


async def test_inline_host_records_and_replays_follow_up(tmp_path):
    held = Gate()
    model = GatedModel(
        {("llm:0",): final("first"), ("llm:1",): final("again")},
        gates={("llm:0",): held},
    )
    h = service_harness(
        tmp_path,
        {"lead": "---\ndescription: Reports\n---\nReport."},
        model,
        runtime="plain",
    )
    run = asyncio.create_task(h.run("lead", "Report", thread="t"))
    try:
        await asyncio.wait_for(held.entered.wait(), 5)
        await h.host.send_input("t", "one more", kind="follow_up")
    finally:
        held.open()
        status = await asyncio.wait_for(run, 5)
    assert isinstance(status, Finished) and status.result.answer == "again"
    replay = await h.replay(status.run_id)
    assert replay.result == status.result and replay.live_calls == 0


async def test_stop_before_provider_dispatch_replays_without_a_charge(
    tmp_path, monkeypatch
):
    model = ScriptedModel({("llm:0",): final("never")})
    h = service_harness(
        tmp_path, {"lead": "---\ndescription: Reports\n---\nReport."}, model
    )
    host = h.host
    assert isinstance(host, LangGraphHost)
    read = host._boundary

    def after_read(scope, kinds, finish):
        decision = read(scope, kinds, finish)
        if scope.path == ("inbox:0",):
            host.backend.inbox.cancel(scope.thread_id, scope.run_id)
        return decision

    monkeypatch.setattr(host, "_boundary", after_read)
    status = await h.run("lead", "Report", thread="t", max_cost_usd=1.0)
    assert isinstance(status, Finished)
    assert status.result.error == "cancelled"
    assert status.result.usage == Usage() and not model.requests
    report = await h.replay(status.run_id)
    assert report.result == status.result and report.live_calls == 0


async def test_cancel_drops_a_window_metered_model_call(tmp_path):
    held = Gate()
    model = GatedModel(tallies(2), gates={("llm:1",): held})
    harness = Harness.from_dir(
        agent_files(tmp_path, {"lead": COUNT_AGENT}),
        model=model,
        tools=[tally_tool()],
        runtime="langgraph",
        home=tmp_path / "home",
        spend=LIMITS,
    )
    guard = SpendLimits(LIMITS, Backend(harness.database).spend)
    run = asyncio.create_task(harness.run("lead", "Count.", thread="t", context=ALICE))
    try:
        await asyncio.wait_for(held.entered.wait(), 5)
        await harness.host.cancel("t")
        status = await asyncio.wait_for(asyncio.shield(run), 3)
    finally:
        held.open()
        await asyncio.gather(run, return_exceptions=True)
    assert isinstance(status, Finished)
    assert status.result.error == "cancelled"
    assert status.result.usage.cost_usd == 2 * PRICE
    assert await guard.spent(ALICE, "user:day") == 2 * PRICE


async def test_cancel_closes_a_paused_spend_question(tmp_path):
    harness = spend_harness(tmp_path, tallies(4), tools=[tally_tool()])
    paused = await harness.run("lead", "Count.", thread="t", context=ALICE)
    question = spend_question(paused)
    await harness.host.cancel("t")
    [decision] = Backend(harness.database).recordings.decisions(paused.run_id)
    assert decision.approval_id == question.question_id
    assert decision.stale == "cancelled"
    with pytest.raises(NoActiveRun):
        await harness.host.send_input("t", "Too late", kind="steer")


async def test_cancel_during_spend_admission_avoids_dispatch(tmp_path, monkeypatch):
    harness = spend_harness(tmp_path, tallies(2), tools=[tally_tool()])
    host = harness.host
    assert isinstance(host, LangGraphHost) and host.spend is not None
    check = host.spend.check
    held = Gate()

    async def guarded(scope, context):
        await held.hold()
        return await check(scope, context)

    monkeypatch.setattr(host.spend, "check", guarded)
    run = asyncio.create_task(harness.run("lead", "Count.", thread="t", context=ALICE))
    try:
        await asyncio.wait_for(held.entered.wait(), 5)
        await host.cancel("t")
    finally:
        held.open()
        status = await asyncio.wait_for(run, 10)
    assert isinstance(status, Finished)
    assert status.result.error == "cancelled" and status.result.usage == Usage()


@pytest.mark.parametrize("runtime", ["plain", "langgraph"])
async def test_fork_carries_steer_from_its_reused_turns(tmp_path, runtime):
    held = Gate()
    model = GatedModel(tallies(3), gates={("llm:0",): held})
    harness = service_harness(
        tmp_path, {"lead": COUNT_AGENT}, model, tools=[tally_tool()], runtime=runtime
    )
    run = asyncio.create_task(harness.run("lead", "Count.", thread="source"))
    try:
        await asyncio.wait_for(held.entered.wait(), 5)
        await harness.host.send_input("source", "Count the steer.", kind="steer")
    finally:
        held.open()
        await asyncio.wait_for(run, 10)
    model.requests.clear()
    fork = await harness.host.fork("source", from_step=2)
    assert isinstance(fork, Finished)
    [live] = model.requests
    assert live.path == ("llm:2",)
    assert seen(live).count("Count the steer.") == 1
