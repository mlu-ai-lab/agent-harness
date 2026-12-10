"""U39 and U40 (M1a): cost recording and the cost cap (K11, K4, E2, ADR 0027).

The scripted model reports a fixed `Usage` per call at a fixed price
(tests/support.py: USAGE, PRICE).
"""

from decimal import Decimal

import pytest

from agents.harness import Harness
from agents.toolloop import ToolLoopBrain, delegate_spec
from agents.tools import tool
from contract.approvals import ApprovalsExtension
from contract.ledger import LedgerExtension
from contract.sqlite import SQLiteApprovalStore, SQLiteLedgerStore
from kernel.effects import AgentResult, Decision, SideEffect
from kernel.ports import Finished, ModelResult, Paused, Usage
from ports.jsonschema import JsonSchemaValidator
from ports.recording_observer import RecordingObserver
from tests.harness import host
from tests.support import (
    PRICE,
    UNPRICED,
    USAGE,
    RaisingModel,
    ScriptedModel,
    response,
    spec,
)

TASK = "Why did signups drop?"
RECORD = spec("record", risk="write")
SEND = spec("send", requires_approval=True)


def final(answer):
    return response(calls=[("call_0", "final_answer", {"answer": answer})])


def record(value):
    return response(calls=[("call_0", "record", {"value": value})])


class Partial(ToolLoopBrain):
    """Reports how far it got when the run stops (the kernel's partial_answer hook)."""

    def partial_answer(self, state):
        return f"{state.turn} model calls"


def lead(tools=(), *, delegates=None):
    return Partial("lead", "Investigate.", list(tools), delegates=delegates)


def ask_helper():
    return delegate_spec("ask_helper", "Helps.")


def build(root, brains, script, **options):
    db = root / "harness.sqlite"
    return host(
        root,
        brains,
        model=ScriptedModel(script),
        validator=JsonSchemaValidator(),
        extensions=[
            LedgerExtension(SQLiteLedgerStore(db)),
            ApprovalsExtension(SQLiteApprovalStore(db)),
        ],
        **options,
    )


def total(*usages):
    return sum(usages, Usage())


@pytest.mark.xfail(strict=True, raises=NotImplementedError, reason="#49")
@pytest.mark.parametrize("runtime", ["plain", "langgraph"])
async def test_U39_usage_reaches_the_result_and_the_observer(tmp_path, runtime):
    expected = total(USAGE, USAGE, USAGE, USAGE)
    observer = RecordingObserver()
    brains = [
        lead([ask_helper()], delegates={"ask_helper": "helper"}),
        ToolLoopBrain("helper", "Help.", []),
    ]
    script = {
        ("llm:0",): response(
            calls=[
                ("call_0", "ask_helper", {"task": "channels"}),
                ("call_1", "ask_helper", {"task": "countries"}),
            ]
        ),
        ("agent:0.0", "llm:0"): final("paid search"),
        ("agent:0.1", "llm:0"): final("all countries"),
        ("llm:1",): final("paid search, all countries"),
    }
    h = build(tmp_path, brains, script, runtime=runtime, observers=[observer])
    result = (await h.start("t", "lead", TASK)).result
    assert result.status == "done"
    assert result.usage == expected
    assert result.usage.cost_usd == 4 * PRICE
    finished = [r for r in observer.records if r["kind"] == "effect_finished"]
    model_calls = [r for r in finished if r["effect"]["kind"] == "llm"]
    assert len(model_calls) == 4
    for r in model_calls:
        assert Usage.model_validate(r["usage"]) == USAGE
        assert ModelResult.model_validate(r["result"]["value"]).usage == USAGE
    children = [r for r in finished if r["effect"]["kind"] == "agent"]
    assert [
        AgentResult.model_validate(r["result"]["value"]).usage for r in children
    ] == [
        USAGE,
        USAGE,
    ]


@pytest.mark.xfail(strict=True, raises=NotImplementedError, reason="#49")
async def test_U39_a_resumed_run_counts_the_same(tmp_path):
    expected = total(USAGE, USAGE)
    script = {("llm:0",): response(calls=[("call_0", "send", {"value": "x"})])}
    script[("llm:1",)] = final("sent")
    h = build(tmp_path, [lead([SEND])], script, runtime="langgraph")
    paused = await h.start("t", "lead", TASK)
    assert isinstance(paused, Paused)
    answers = {
        r.approval_id: Decision(approved=True, args_hash=r.args_hash, approver="mi")
        for r in paused.requests
    }
    done = await h.resume("t", answers)
    assert isinstance(done, Finished)
    assert done.result.usage == expected


@pytest.mark.xfail(strict=True, raises=NotImplementedError, reason="#49")
@pytest.mark.parametrize("runtime", ["plain", "langgraph"])
async def test_U40_a_spent_cap_stops_before_the_next_model_call(tmp_path, runtime):
    script = {
        ("llm:0",): record("a"),
        ("llm:1",): record("b"),
        ("llm:2",): final("over budget"),
    }
    h = build(tmp_path, [lead([RECORD])], script, runtime=runtime)
    status = await h.start("t", "lead", TASK, max_cost_usd=0.02)
    assert isinstance(status, Finished)
    result = status.result
    assert (result.status, result.error) == ("stopped", "cost budget spent")
    assert result.answer == "2 model calls"
    assert result.steps == 4  # two model calls, two tool calls
    assert result.usage.cost_usd == 2 * PRICE
    assert [r.path for r in h.model.requests] == [("llm:0",), ("llm:1",)]


@pytest.mark.xfail(strict=True, raises=NotImplementedError, reason="#49")
@pytest.mark.parametrize("runtime", ["plain", "langgraph"])
async def test_U40_sub_agents_share_the_cap(tmp_path, runtime):
    # Cap 0.04 at 0.01 a call. The first child starts with 0.03 left and needs one
    # call; the second starts with 0.01 left, so it stops before its second call,
    # with its side effect listed; then the parent stops before its third call.
    observer = RecordingObserver()
    brains = [
        lead([ask_helper()], delegates={"ask_helper": "helper"}),
        Partial("helper", "Help.", [RECORD]),
    ]
    script = {
        ("llm:0",): response(calls=[("call_0", "ask_helper", {"task": "look"})]),
        ("agent:0.0", "llm:0"): final("looked"),
        ("llm:1",): response(calls=[("call_0", "ask_helper", {"task": "fix it"})]),
        ("agent:1.0", "llm:0"): record("1"),
        ("agent:1.0", "llm:1"): final("child over budget"),
        ("llm:2",): final("parent over budget"),
    }
    h = build(tmp_path, brains, script, runtime=runtime, observers=[observer])
    result = (await h.start("t", "lead", TASK, max_cost_usd=0.04)).result
    assert (result.status, result.error) == ("stopped", "cost budget spent")
    assert result.answer == "2 model calls"
    assert result.usage.cost_usd == 4 * PRICE
    assert [r.path for r in h.model.requests] == [
        ("llm:0",),
        ("agent:0.0", "llm:0"),
        ("llm:1",),
        ("agent:1.0", "llm:0"),
    ]
    first, second = [
        r["result"]
        for r in observer.records
        if r["kind"] == "effect_finished" and r["effect"]["kind"] == "agent"
    ]
    assert first["error_kind"] is None
    assert AgentResult.model_validate(first["value"]).usage == USAGE
    assert second["error_kind"] == "permanent"
    stopped = AgentResult.model_validate(second["value"])
    assert (stopped.status, stopped.error) == ("stopped", "cost budget spent")
    assert stopped.answer == "1 model calls"
    assert stopped.usage == USAGE
    assert stopped.side_effects == [
        SideEffect(path=("agent:1.0", "tool:0.0"), tool="record", status="done")
    ]


@pytest.mark.xfail(strict=True, raises=NotImplementedError, reason="#49")
@pytest.mark.parametrize(("agent_cap", "run_cap"), [(0.02, 0.05), (0.05, 0.02)])
async def test_U40_the_tighter_cap_applies(tmp_path, agent_cap, run_cap):
    script = {(f"llm:{i}",): record(str(i)) for i in range(5)}
    h = build(tmp_path, [lead([RECORD])], script, max_cost_usd=agent_cap)
    result = (await h.start("t", "lead", TASK, max_cost_usd=run_cap)).result
    assert (result.status, result.error) == ("stopped", "cost budget spent")
    assert result.usage.cost_usd == Decimal("0.02")
    assert len(h.model.requests) == 2


@pytest.mark.xfail(strict=True, raises=NotImplementedError, reason="#49")
async def test_U40_a_model_with_no_price_fails_a_capped_run(tmp_path):
    script = {("llm:0",): response("hello", usage=UNPRICED), ("llm:1",): final("x")}
    h = build(tmp_path, [lead()], script)
    result = (await h.start("t", "lead", TASK, max_cost_usd=1.0)).result
    assert result.status == "failed"
    assert result.error is not None and "price" in result.error
    # Without a cap the same model runs: its cost is unknown, not an error.
    uncapped = build(tmp_path / "uncapped", [lead()], script)
    assert (await uncapped.start("t", "lead", TASK)).result.status == "done"


@tool(risk="write")
def note(value: str) -> str:
    """Write a note."""
    return "noted " + value


@pytest.mark.xfail(strict=True, raises=NotImplementedError, reason="#49")
async def test_U40_a_replay_of_a_capped_run_stops_at_the_same_step(tmp_path):
    agents = tmp_path / "agents"
    agents.mkdir()
    (agents / "lead.md").write_text(
        "---\ndescription: Investigates\ntools: [note]\n---\nInvestigate.\n"
    )
    script = {
        (f"llm:{i}",): response(calls=[("call_0", "note", {"value": str(i)})])
        for i in range(5)
    }
    home = tmp_path / ".harness"
    harness = Harness.from_dir(
        agents, model=ScriptedModel(script), tools=[note], home=home
    )
    recorded = await harness.run("lead", TASK, max_cost_usd=0.02)
    assert isinstance(recorded, Finished)
    assert recorded.result.error == "cost budget spent"
    model = RaisingModel()
    again = Harness.from_dir(agents, model=model, tools=[note], home=home)
    report = await again.replay(recorded.run_id)
    assert report.result == recorded.result
    assert report.live_calls == 0 and model.requests == []
