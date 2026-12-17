"""U60 and U61 (M2a, #177): mid-run input, cancel and timeouts (K10, ADR 0084).

Driven on LangGraph through the public Host API (`Harness.host`), with a scripted
model and gates that hold a tool or model call until the test opens them. A
string message reaches a tool-loop brain's model as a user text message.

A gated model call the kernel should drop, but that nothing ever drops, raises
`NeverDropped` (a `NotImplementedError`) after `HELD_S`, so a test whose stub
never stops a run fails for the stub's reason rather than hanging.
"""

import asyncio
import json
from decimal import Decimal

import pytest

from agents.cli import main, result
from agents.harness import Harness
from agents.tools import tool
from contract.fence import Fence, StaleFence, fenced
from kernel.agent import CANCELLED, TIMEOUT
from kernel.effects import AgentResult, CallLLM
from kernel.ports import Finished, NoActiveRun, Paused
from runtimes.wiring import Backend
from tests.blocks import requests_at, seen
from tests.harness import host as script_host
from tests.server import Gate, service_harness
from tests.support import (
    PRICE,
    ScriptBrain,
    ScriptedModel,
    backends,
    final,
    response,
    run_scope,
    stub_xfail,
    text,
)

HELD_S = 8
STEER, FOLLOW = "STEER-7f2c: mention churn too", "FOLLOW-3b9d: now email it"

LEAD = """---
description: Prepares and publishes reports
tools: [lookup, step_a, step_b, fire, publish]
delegates: [helper]
---
You prepare reports.
"""
HELPER = """---
description: Drafts sections
tools: [step_a]
---
You draft sections.
"""
FILES = {"lead": LEAD, "helper": HELPER}
GATES: dict[str, Gate] = {}
RAN: list[str] = []


class NeverDropped(NotImplementedError):
    """A held call nothing stopped: K10 isn't built."""


async def held(name: str) -> None:
    gate = GATES.get(name)
    if gate is not None:
        try:
            await asyncio.wait_for(gate.hold(), HELD_S)
        except TimeoutError:
            raise NeverDropped(
                f"#177: nothing stopped the held call {name!r}"
            ) from None


@tool
def lookup(metric: str) -> str:
    """Look a metric up."""
    RAN.append("lookup")
    return f"{metric} +4%"


@tool(risk="write")
async def step_a(note: str) -> str:
    """Do step A."""
    await held("a")
    RAN.append("step_a")
    return "a done"


@tool(risk="write")
async def step_b(note: str) -> str:
    """Do step B."""
    await held("b")
    RAN.append("step_b")
    return "b done"


@tool(risk="irreversible")
async def fire(target: str) -> str:
    """Send something that can't be taken back."""
    await held("fire")
    RAN.append("fire")
    return "fired"


@tool(risk="write", approval=True)
def publish(text: str) -> str:
    """Publish a report."""
    RAN.append("publish")
    return "published"


TOOLS = [lookup, step_a, step_b, fire, publish]


class GatedModel(ScriptedModel):
    """A ScriptedModel whose calls at `gates`' paths wait for their gate first."""

    def __init__(self, script, gates=None):
        super().__init__(script)
        self.gates = dict(gates or {})

    async def complete(self, request):
        gate = self.gates.get(tuple(request.path))
        if gate is not None:
            self.requests.append(request)
            try:
                await asyncio.wait_for(gate.hold(), HELD_S)
            except TimeoutError:
                raise NeverDropped(
                    "#177: nothing dropped the held model call"
                ) from None
            self.requests.pop()
        return await super().complete(request)


@pytest.fixture(autouse=True)
def fresh_gates():
    GATES.clear()
    RAN.clear()
    yield
    for gate in GATES.values():
        gate.open()


def gate(name: str) -> Gate:
    GATES[name] = Gate()
    return GATES[name]


def harness(tmp_path, model, **options):
    return service_harness(tmp_path, FILES, model, tools=TOOLS, **options)


def calls(*specs):
    return response(calls=[(f"c{i}", n, a) for i, (n, a) in enumerate(specs)])


async def finished(task) -> AgentResult:
    status = await asyncio.wait_for(task, 30)
    assert isinstance(status, Finished), status
    return status.result


def position(request, needle: str) -> int:
    """The index of the first message whose text holds `needle`; -1 when none."""
    for index, message in enumerate(request.messages):
        if needle in text(message):
            return index
    return -1


async def cleanup(task) -> None:
    for g in GATES.values():
        g.open()
    if not task.done():
        task.cancel()
    await asyncio.gather(task, return_exceptions=True)


# ---- U60: steer and follow-up ------------------------------------------------


@stub_xfail("#177")
async def test_U60_a_steer_joins_after_the_batch_in_flight(tmp_path):
    a, b = gate("a"), gate("b")
    model = ScriptedModel(
        {
            ("llm:0",): calls(("step_a", {"note": "x"}), ("step_b", {"note": "y"})),
            ("llm:1",): final("done with churn"),
        }
    )
    h = harness(tmp_path, model)
    run = asyncio.create_task(h.run("lead", "Prepare the report", thread="t"))
    try:
        await asyncio.wait_for(asyncio.gather(a.entered.wait(), b.entered.wait()), 10)
        await h.host.send_input("t", STEER, kind="steer")
        assert [r.path for r in model.requests] == [("llm:0",)]
        assert STEER not in seen(model.requests[0])
        a.open()
        await asyncio.sleep(0.2)
        assert len(model.requests) == 1, "the batch hasn't finished: no model call yet"
        b.open()
        outcome = await finished(run)
    finally:
        await cleanup(run)
    assert outcome.status == "done"
    [next_call] = requests_at(model, ("llm:1",))
    steer_at = position(next_call, STEER)
    assert steer_at > max(position(next_call, "a done"), position(next_call, "b done"))
    assert seen(next_call).count(STEER) == 1


@stub_xfail("#177")
async def test_U60_a_follow_up_waits_until_the_root_would_end(tmp_path):
    a = gate("a")
    model = ScriptedModel(
        {
            ("llm:0",): calls(("step_a", {"note": "x"})),
            ("llm:1",): final("first answer"),
            ("llm:2",): final("second answer"),
        }
    )
    h = harness(tmp_path, model)
    run = asyncio.create_task(h.run("lead", "Prepare the report", thread="t"))
    try:
        await asyncio.wait_for(a.entered.wait(), 10)
        await h.host.send_input("t", FOLLOW, kind="follow_up")
        a.open()
        outcome = await finished(run)
    finally:
        await cleanup(run)
    assert (outcome.status, outcome.answer) == ("done", "second answer")
    [first, follow] = requests_at(model, ("llm:1",)) + requests_at(model, ("llm:2",))
    assert FOLLOW not in seen(first), "a follow-up never joins before the end"
    assert seen(follow).count(FOLLOW) == 1


@stub_xfail("#177")
async def test_U60_input_to_a_paused_run_is_read_once_after_the_resume(tmp_path):
    model = ScriptedModel(
        {
            ("llm:0",): calls(("publish", {"text": "report"})),
            ("llm:1",): calls(("lookup", {"metric": "churn"})),
            ("llm:2",): final("published with churn"),
        }
    )
    h = harness(tmp_path, model)
    paused = await h.run("lead", "Publish the report", thread="t")
    assert isinstance(paused, Paused)
    await h.host.send_input("t", STEER, kind="steer")
    [request] = paused.requests
    done = await h.resume(paused, {request.approval_id: h.approve(request, "Mi")})
    assert isinstance(done, Finished) and done.result.status == "done"
    [after] = requests_at(model, ("llm:1",))
    [last] = requests_at(model, ("llm:2",))
    assert position(after, STEER) > position(after, "published")
    assert seen(after).count(STEER) == 1 and seen(last).count(STEER) == 1


@stub_xfail("#177")
async def test_U60_sub_agents_never_see_input(tmp_path):
    a = gate("a")
    model = ScriptedModel(
        {
            ("llm:0",): calls(("ask_helper", {"task": "Draft the intro"})),
            ("agent:0.0", "llm:0"): calls(("step_a", {"note": "intro"})),
            ("agent:0.0", "llm:1"): final("intro drafted"),
            ("llm:1",): final("report ready"),
        }
    )
    h = harness(tmp_path, model)
    run = asyncio.create_task(h.run("lead", "Prepare the report", thread="t"))
    try:
        await asyncio.wait_for(a.entered.wait(), 10)
        await h.host.send_input("t", STEER, kind="steer")
        a.open()
        outcome = await finished(run)
    finally:
        await cleanup(run)
    assert outcome.status == "done"
    for request in model.requests:
        if request.path[0].startswith("agent:"):
            assert STEER not in seen(request), request.path
    [root_next] = requests_at(model, ("llm:1",))
    assert seen(root_next).count(STEER) == 1


@stub_xfail("#177")
async def test_U60_a_replay_serves_the_input_from_the_recording(tmp_path):
    a = gate("a")
    model = ScriptedModel(
        {
            ("llm:0",): calls(("step_a", {"note": "x"})),
            ("llm:1",): final("done with churn"),
        }
    )
    h = harness(tmp_path, model)
    run = asyncio.create_task(h.run("lead", "Prepare the report", thread="t"))
    try:
        await asyncio.wait_for(a.entered.wait(), 10)
        await h.host.send_input("t", STEER, kind="steer")
        a.open()
        status = await asyncio.wait_for(run, 30)
    finally:
        await cleanup(run)
    report = await h.replay(status.run_id)
    # A replay runs on a fresh thread whose inbox is empty: only the recording
    # can give the model the view it saw.
    assert report.first_divergence is None
    assert report.live_calls == 0
    assert report.result is not None and report.result.answer == "done with churn"


@stub_xfail("#177")
@pytest.mark.parametrize("tmp_stores", backends(None), indirect=True)
def test_U60_the_inbox_is_read_once_under_the_fence(tmp_stores):
    inbox, lock = Backend(tmp_stores.database).inbox, tmp_stores.lock
    first = inbox.put("t", "r", "steer", STEER)
    second = inbox.put("t", "r", "follow_up", {"text": FOLLOW})
    assert second > first
    old = lock.acquire("t")
    lock.release(old)
    current = lock.acquire("t")
    try:
        step = run_scope("inbox:1", thread="t", run="r")
        with fenced(Fence(thread_id="t", token=old.token)), pytest.raises(StaleFence):
            inbox.take(step, frozenset({"steer"}))
        with fenced(current):
            [taken] = inbox.take(step, frozenset({"steer"}))
            assert (taken.seq, taken.kind, taken.message) == (first, "steer", STEER)
            assert inbox.take(step, frozenset({"steer"})) == [
                taken
            ]  # the same step again
            later = run_scope("inbox:2", thread="t", run="r")
            assert inbox.take(later, frozenset({"steer"})) == []  # read once
            [followed] = inbox.take(later, frozenset({"follow_up"}))
            assert followed.message == {"text": FOLLOW}
    finally:
        lock.release(current)
    assert (
        inbox.take(run_scope("inbox:0", thread="t", run="other"), frozenset({"steer"}))
        == []
    )
    assert not inbox.cancelled("t", "r")
    inbox.cancel("t", "r")
    inbox.cancel("t", "r")
    assert inbox.cancelled("t", "r") and not inbox.cancelled("t", "other")


@stub_xfail("#177")
async def test_U60_input_without_an_unfinished_run_is_refused(tmp_path):
    model = ScriptedModel({("llm:0",): final("done")})
    h = harness(tmp_path, model)
    with pytest.raises(NoActiveRun):
        await h.host.send_input("nobody", STEER, kind="steer")
    status = await h.run("lead", "Prepare the report", thread="t")
    assert isinstance(status, Finished)
    for kind in ("steer", "follow_up"):
        with pytest.raises(NoActiveRun):
            await h.host.send_input("t", STEER, kind=kind)


# ---- U61: cancel and timeouts ---------------------------------------------------


@stub_xfail("#177")
async def test_U61_a_cancel_during_a_model_call_drops_and_charges_it(tmp_path):
    held_call = Gate()
    model = GatedModel(
        {
            ("llm:0",): calls(("lookup", {"metric": "signups"})),
            ("llm:1",): final("never"),
        },
        gates={("llm:1",): held_call},
    )
    h = harness(tmp_path, model)
    run = asyncio.create_task(
        h.run("lead", "Prepare the report", thread="t", max_cost_usd=1.0)
    )
    try:
        await asyncio.wait_for(held_call.entered.wait(), 10)
        await h.host.cancel("t")
        outcome = await finished(run)
    finally:
        await cleanup(run)
    assert (outcome.status, outcome.error) == ("stopped", CANCELLED)
    # One answered call, and the dropped one charged at the step's basis (ADR 0062).
    assert outcome.usage.cost_usd == 2 * PRICE
    assert [r.path for r in model.requests] == [("llm:0",), ("llm:1",)]


@stub_xfail("#177")
async def test_U61_a_cancel_during_a_tool_batch_lets_the_tools_finish(tmp_path):
    a, b = gate("a"), gate("b")
    model = ScriptedModel(
        {
            ("llm:0",): calls(("step_a", {"note": "x"}), ("step_b", {"note": "y"})),
            ("llm:1",): final("never"),
        }
    )
    h = harness(tmp_path, model)
    run = asyncio.create_task(h.run("lead", "Prepare the report", thread="t"))
    try:
        await asyncio.wait_for(asyncio.gather(a.entered.wait(), b.entered.wait()), 10)
        await h.host.cancel("t")
        a.open()
        b.open()
        outcome = await finished(run)
    finally:
        await cleanup(run)
    assert (outcome.status, outcome.error) == ("stopped", CANCELLED)
    assert sorted(RAN) == ["step_a", "step_b"] and (a.calls, b.calls) == (1, 1)
    assert sorted((e.tool, e.status) for e in outcome.side_effects) == [
        ("step_a", "done"),
        ("step_b", "done"),
    ]
    ledger = Backend(h.database).ledger
    records = ledger.under(run_scope(thread="t", run=outcome_run(h)))
    assert sorted((r.tool, r.entry.status) for r in records) == [
        ("step_a", "done"),
        ("step_b", "done"),
    ]
    assert requests_at(model, ("llm:1",)) == [], "no model call after a cancel"
    events = Backend(h.database).outbox.read(0)
    started = {e["toolCallId"] for e in events if e["type"] == "TOOL_CALL_START"}
    answered = {e["toolCallId"] for e in events if e["type"] == "TOOL_CALL_RESULT"}
    assert started and started == answered, "no tool call is left open"


def outcome_run(h) -> str:
    latest = Backend(h.database).stamps.latest("t")
    assert latest is not None
    return latest[0]


@stub_xfail("#177")
async def test_U61_a_cancel_during_an_irreversible_call_leaves_its_outcome_known(
    tmp_path,
):
    fired = gate("fire")
    model = ScriptedModel(
        {
            ("llm:0",): calls(("fire", {"target": "campaign-9"})),
            ("llm:1",): final("never"),
        }
    )
    h = harness(tmp_path, model)
    run = asyncio.create_task(h.run("lead", "Fire it", thread="t"))
    try:
        await asyncio.wait_for(fired.entered.wait(), 10)
        await h.host.cancel("t")
        fired.open()
        outcome = await finished(run)
    finally:
        await cleanup(run)
    assert (outcome.status, outcome.error) == ("stopped", CANCELLED)
    assert [(e.tool, e.status) for e in outcome.side_effects] == [("fire", "done")]
    assert RAN == ["fire"]


@stub_xfail("#177")
async def test_U61_a_run_timeout_stops_it_like_a_cancel(tmp_path):
    model = GatedModel({("llm:0",): final("never")}, gates={("llm:0",): Gate()})
    h = harness(tmp_path, model)
    status = await asyncio.wait_for(
        h.run("lead", "Prepare the report", thread="t", timeout_s=0.5), 30
    )
    assert isinstance(status, Finished)
    assert (status.result.status, status.result.error) == ("stopped", TIMEOUT)


@stub_xfail("#177")
async def test_U61_the_agent_files_timeout_applies_when_tighter(tmp_path):
    files = {
        "lead": LEAD.replace(
            "delegates: [helper]", "delegates: [helper]\ntimeout_s: 0.5"
        )
    }
    model = GatedModel({("llm:0",): final("never")}, gates={("llm:0",): Gate()})
    h = service_harness(tmp_path, files | {"helper": HELPER}, model, tools=TOOLS)
    status = await asyncio.wait_for(
        h.run("lead", "Prepare the report", thread="t", timeout_s=60), 30
    )
    assert isinstance(status, Finished)
    assert (status.result.status, status.result.error) == ("stopped", TIMEOUT)


@stub_xfail("#177")
async def test_U61_a_model_call_timeout_stops_the_run(tmp_path):
    # The per-call timeout is `CallLLM.settings["timeout_s"]` (ADR 0091).
    brain = ScriptBrain(
        [[CallLLM(effect_id="llm:0", messages=[], settings={"timeout_s": 0.3})]]
    )
    model = GatedModel({("llm:0",): final("never")}, gates={("llm:0",): Gate()})
    host = script_host(tmp_path, [brain], runtime="langgraph", model=model)
    status = await asyncio.wait_for(host.start("t", "test", "work"), 30)
    assert isinstance(status, Finished)
    assert (status.result.status, status.result.error) == ("stopped", TIMEOUT)


@stub_xfail("#177")
async def test_U61_cancelling_a_paused_run_ends_it_and_denies_its_questions(tmp_path):
    model = ScriptedModel(
        {
            ("llm:0",): calls(("publish", {"text": "report"})),
            ("llm:1",): final("never"),
        }
    )
    h = harness(tmp_path, model)
    paused = await h.run("lead", "Publish the report", thread="t")
    assert isinstance(paused, Paused)
    await h.host.cancel("t")
    [decided] = Backend(h.database).recordings.decisions(paused.run_id)
    assert decided.decision is not None and not decided.decision.approved
    assert decided.decision.message == CANCELLED
    assert "publish" not in RAN
    assert requests_at(model, ("llm:1",)) == []
    with pytest.raises(NoActiveRun):
        await h.host.send_input("t", STEER, kind="steer")
    # The run is over: the thread takes a new one.
    model.script[("llm:0",)] = final("fresh")
    fresh = await h.run("lead", "Another report", thread="t")
    assert isinstance(fresh, Finished) and fresh.run_id != paused.run_id


@stub_xfail("#177")
def test_U61_just_run_reports_timeout_and_cancelled(tmp_path, monkeypatch, capsys):
    (tmp_path / "agents").mkdir()
    (tmp_path / "agents" / "slow.md").write_text(
        "---\ndescription: Slow\ntimeout_s: 0.5\n---\nYou think.\n"
    )
    monkeypatch.chdir(tmp_path)
    model = GatedModel({("llm:0",): final("never")}, gates={("llm:0",): Gate()})
    # `just run` reports a setup error as a failed run; the key must load first.
    Harness.from_dir(tmp_path / "agents", model=model, home=tmp_path / "check")
    code = main(["slow", "Think", "--json", "--runtime", "langgraph"], model=model)
    printed = json.loads(capsys.readouterr().out)
    assert (code, printed["status"], printed["reason"]) == (3, "stopped", "timeout")
    cancelled = Finished(
        run_id="r",
        result=AgentResult(status="stopped", answer=None, steps=1, error=CANCELLED),
    )
    assert result(cancelled, "t")["reason"] == "cancelled"
    assert Decimal(0) <= Decimal(str(printed["cost"] or 0))
