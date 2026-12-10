"""K11 beyond U39 and U40: what a caller sees of usage sums and the cost cap.

The scripted model charges USAGE (0.01) per call unless a script says otherwise.
"""

import math
from decimal import Decimal, localcontext

import pytest

from contract.approvals import ApprovalsExtension
from contract.ledger import LedgerExtension
from contract.sqlite import SQLiteApprovalStore, SQLiteLedgerStore
from kernel.agent import Registry, make_agent
from kernel.batch import DuplicateEffectId
from kernel.effects import (
    AgentResult,
    CallLLM,
    Decision,
    Done,
    ModelFailure,
    RunAgent,
    SideEffect,
    Usage,
)
from kernel.ports import ModelResult
from kernel.subagents import cost_shares
from ports.jsonschema import JsonSchemaValidator
from runtimes.plain import PlainHost
from tests.harness import host
from tests.support import (
    PRICE,
    UNPRICED,
    USAGE,
    ScriptBrain,
    ScriptedModel,
    Tools,
    call,
    response,
    run_module,
    spec,
)

SPENT = "cost budget spent"


def llm(n):
    return [CallLLM(effect_id=f"llm:{n}", messages=[])]


def delegate(*names, turn=1):
    return [
        RunAgent(effect_id=f"agent:{turn}.{i}", agent=name, task="small")
        for i, name in enumerate(names)
    ]


def paths(model):
    return [r.path for r in model.requests]


# Usage sums.


def test_usages_add_tokens_and_cost():
    a = Usage(input=1, output=2, cache_read=3, cache_write=4, cost_usd=Decimal("0.01"))
    b = Usage(
        input=10, output=20, cache_read=30, cache_write=40, cost_usd=Decimal("0.02")
    )
    assert a + b == Usage(
        input=11, output=22, cache_read=33, cache_write=44, cost_usd=Decimal("0.03")
    )


def test_the_empty_usage_adds_nothing():
    assert Usage() + USAGE == USAGE
    assert USAGE + Usage() == USAGE
    assert Usage() + Usage() == Usage()


def test_a_call_with_no_price_makes_the_total_cost_unknown():
    for total in (USAGE + UNPRICED, UNPRICED + USAGE, UNPRICED + UNPRICED):
        assert total.cost_usd is None
    assert (USAGE + UNPRICED).input == 200


# Shares of what is left.


def dollars(effect_ids, left):
    """The shares of `left` as a list in listed order; every one is a number."""
    split = cost_shares(effect_ids, Decimal(left))
    assert list(split) == list(effect_ids)
    return [share for share in split.values() if share is not None]


def exact_sum(shares):
    with localcontext(prec=100):
        return sum(shares, Decimal(0))


def test_cost_shares_split_evenly_and_never_exceed_what_is_left():
    assert dollars(["a", "b"], "0.04") == [Decimal("0.02"), Decimal("0.02")]
    a, b, c = dollars(["a", "b", "c"], "0.01")
    assert a + b + c <= Decimal("0.01")
    assert a >= b == c > 0
    assert dollars(["a"], "-0.003") == [Decimal(0)]
    assert cost_shares(["a", "b"], None) == {"a": None, "b": None}
    assert cost_shares([], Decimal(1)) == {}
    for n in range(1, 8):
        for left in ("0.07", "1", "2", "0.000000123", "12.3456789"):
            split = dollars([str(i) for i in range(n)], left)
            assert len(split) == n
            assert exact_sum(split) <= Decimal(left)
            assert split == sorted(split, reverse=True)


def test_cost_shares_never_round_above_what_is_left():
    # 2 / 3 doesn't end in 28 digits: a remainder computed from a rounded product
    # would round the first share up, past what is left.
    split = dollars(["a", "b", "c"], "2")
    assert exact_sum(split) <= Decimal(2)
    assert len(set(split)) == 1  # what rounding leaves stays with the parent


# Caps are checked where they come in.


@pytest.mark.parametrize("cap", [0, -0.01, math.nan, math.inf, True, "0.1"])
def test_an_agent_cap_must_be_a_positive_finite_number(cap):
    with pytest.raises(ValueError):
        make_agent(ScriptBrain(), max_cost_usd=cap)


@pytest.mark.parametrize("runtime", ["plain", "langgraph"])
@pytest.mark.parametrize("cap", [0, -1.0, math.nan])
async def test_a_run_cap_must_be_a_positive_finite_number(tmp_path, runtime, cap):
    model = ScriptedModel({("llm:0",): response("hi")})
    h = host(tmp_path, [ScriptBrain([llm(0)])], runtime=runtime, model=model)
    with pytest.raises(ValueError):
        await h.start("t", "test", "task", max_cost_usd=cap)
    assert model.requests == []


# Where the check sits.


@pytest.mark.parametrize("runtime", ["plain", "langgraph"])
async def test_concurrent_children_split_what_is_left_evenly(tmp_path, runtime):
    # 0.05 cap, 0.01 spent: each child gets 0.02, so two calls each, then the
    # parent has spent 0.05 and stops before its next call.
    children = [ScriptBrain([llm(0), llm(1), llm(2)], name=n) for n in ("a", "b")]
    parent = ScriptBrain(
        [llm(0), delegate("a", "b"), llm(2)], delegates={"a": "a", "b": "b"}
    )
    script: dict[tuple[str, ...], ModelResult] = {("llm:0",): response("go")}
    script |= {
        (f"agent:1.{i}", f"llm:{n}"): response("x") for i in (0, 1) for n in (0, 1)
    }
    model = ScriptedModel(script)
    h = host(tmp_path, [parent, *children], runtime=runtime, model=model)
    result = (await h.start("t", "test", "task", max_cost_usd=0.05)).result
    assert (result.status, result.error) == ("stopped", SPENT)
    assert result.usage.cost_usd == 5 * PRICE
    assert sorted(paths(model)) == sorted(
        [("llm:0",), *((f"agent:1.{i}", f"llm:{n}") for i in (0, 1) for n in (0, 1))]
    )
    for child in (AgentResult.model_validate(r.value) for r in result_of(h, 1)):
        assert (child.status, child.error, child.usage.cost_usd) == (
            "stopped",
            SPENT,
            2 * PRICE,
        )


def result_of(h, turn):
    """The parent's folded results of `turn`, from its brain."""
    return h.registry.agents["test"].brain.folded[turn]


async def test_a_child_delegated_after_the_cap_is_spent_makes_no_model_call(tmp_path):
    # It still starts: its tool runs (tools cost nothing), its model call doesn't.
    child = ScriptBrain([[call()], llm(1)], name="helper", tools=[spec()])
    parent = ScriptBrain(
        [llm(0), delegate("helper"), llm(2)], delegates={"h": "helper"}
    )
    model = ScriptedModel({("llm:0",): response("go")})
    tools = Tools()
    h = host(
        tmp_path,
        [parent, child],
        model=model,
        tools=tools,
        validator=JsonSchemaValidator(),
    )
    result = (await h.start("t", "test", "task", max_cost_usd=0.01)).result
    assert (result.status, result.error) == ("stopped", SPENT)
    assert paths(model) == [("llm:0",)]
    assert [ctx.scope.path for _, ctx in tools.calls] == [("agent:1.0", "tool:0.0")]
    (folded,) = result_of(h, 1)
    stopped = AgentResult.model_validate(folded.value)
    assert folded.error_kind == "permanent"
    assert (stopped.status, stopped.error, stopped.steps) == ("stopped", SPENT, 1)
    assert stopped.usage == Usage()


async def test_a_batch_mixing_a_model_call_and_a_tool_does_not_start_once_spent(
    tmp_path,
):
    mixed = [*llm(1), call(effect_id="tool:1.1")]
    brain = ScriptBrain([llm(0), mixed], tools=[spec()])
    model = ScriptedModel({("llm:0",): response("go"), ("llm:1",): response("x")})
    tools = Tools()
    h = host(
        tmp_path, [brain], model=model, tools=tools, validator=JsonSchemaValidator()
    )
    result = (await h.start("t", "test", "task", max_cost_usd=0.01)).result
    assert (result.status, result.error, result.steps) == ("stopped", SPENT, 1)
    assert paths(model) == [("llm:0",)]
    assert tools.calls == []


def several_calls(n, turn=0):
    return [CallLLM(effect_id=f"llm:{turn}.{i}", messages=[]) for i in range(n)]


@pytest.mark.parametrize("runtime", ["plain", "langgraph"])
async def test_a_capped_batch_with_several_model_calls_never_starts(tmp_path, runtime):
    # #84: three calls checked once would spend 0.03 under a 0.01 cap, two calls
    # past it where K11 allows one. The cap can't hold them, so it fails closed.
    batch = [*several_calls(3), call(effect_id="tool:0.3")]
    script = {(f"llm:0.{i}",): response("x") for i in range(3)}
    model, tools = ScriptedModel(script), Tools()
    h = host(
        tmp_path,
        [ScriptBrain([batch], tools=[spec()])],
        runtime=runtime,
        model=model,
        tools=tools,
        validator=JsonSchemaValidator(),
    )
    result = (await h.start("t", "test", "task", max_cost_usd=0.01)).result
    assert result.status == "failed"
    assert result.error is not None and "one model call" in result.error
    assert (result.steps, result.usage) == (0, Usage())
    assert (model.requests, tools.calls) == ([], [])


async def test_an_uncapped_batch_may_hold_several_model_calls(tmp_path):
    script = {(f"llm:0.{i}",): response("x") for i in range(2)}
    model = ScriptedModel(script)
    h = host(tmp_path, [ScriptBrain([several_calls(2)])], model=model)
    result = (await h.start("t", "test", "task")).result
    assert (result.status, result.usage.cost_usd) == ("done", 2 * PRICE)
    assert sorted(paths(model)) == [("llm:0.0",), ("llm:0.1",)]


async def test_a_child_keeps_its_own_cap_under_an_uncapped_run(tmp_path):
    child = ScriptBrain([llm(0), llm(1)], name="helper")
    parent = ScriptBrain([delegate("helper", turn=0)], delegates={"h": "helper"})
    script = {("agent:0.0", f"llm:{n}"): response("x") for n in (0, 1)}
    model = ScriptedModel(script)
    agents = [make_agent(parent), make_agent(child, max_cost_usd=0.01)]
    registry = Registry(agents={a.brain.name: a for a in agents}, run_step_budget=50)
    h = PlainHost(registry, model=model, tools=Tools())
    result = (await h.start("t", "test", "task")).result
    assert result.status == "done"
    assert paths(model) == [("agent:0.0", "llm:0")]
    assert result.usage == USAGE


async def test_a_model_with_no_price_in_a_child_fails_the_capped_run(tmp_path):
    child = ScriptBrain([llm(0), llm(1)], name="helper")
    parent = ScriptBrain(
        [delegate("helper", turn=0), llm(1)], delegates={"h": "helper"}
    )
    script = {
        ("agent:0.0", "llm:0"): response("x", usage=UNPRICED),
        ("llm:1",): response("y"),
    }
    model = ScriptedModel(script)
    h = host(tmp_path, [parent, child], model=model)
    result = (await h.start("t", "test", "task", max_cost_usd=1.0)).result
    assert result.status == "failed"
    assert result.error is not None and "price" in result.error
    assert result.usage.cost_usd is None and result.usage.input == UNPRICED.input
    assert paths(model) == [("agent:0.0", "llm:0")]


@pytest.mark.parametrize("runtime", ["plain", "langgraph"])
async def test_a_model_that_reports_no_usage_fails_a_capped_run(tmp_path, runtime):
    # No tokens and no price: the cap can't be enforced, so it fails closed.
    script = {("llm:0",): response("x", usage=Usage()), ("llm:1",): response("y")}
    model = ScriptedModel(script)
    h = host(tmp_path, [ScriptBrain([llm(0), llm(1)])], model=model, runtime=runtime)
    result = (await h.start("t", "test", "task", max_cost_usd=1.0)).result
    assert result.status == "failed"
    assert result.error is not None and "price" in result.error
    assert paths(model) == [("llm:0",)]


async def test_an_invalid_batch_raises_even_when_the_cap_is_spent(tmp_path):
    brain = ScriptBrain([llm(0), [*llm(1), *llm(1)]])
    h = host(tmp_path, [brain], model=ScriptedModel({("llm:0",): response("x")}))
    with pytest.raises(DuplicateEffectId):
        await h.start("t", "test", "task", max_cost_usd=0.01)


async def test_a_model_failure_keeps_the_usage_so_far(tmp_path):
    script = {
        ("llm:0",): response("x"),
        ("llm:1",): ModelFailure("permanent", "provider down"),
    }
    h = host(tmp_path, [ScriptBrain([llm(0), llm(1)])], model=ScriptedModel(script))
    result = (await h.start("t", "test", "task", max_cost_usd=1.0)).result
    assert (result.status, result.usage) == ("failed", USAGE)


@pytest.mark.parametrize("runtime", ["plain", "langgraph"])
async def test_a_stopped_run_lists_the_side_effects_that_ran(tmp_path, runtime):
    record = spec("record", risk="write")
    brain = ScriptBrain(
        [llm(0), [call("record", effect_id="tool:1.0")], llm(2)], tools=[record]
    )
    ledger = LedgerExtension(SQLiteLedgerStore(tmp_path / "harness.sqlite"))
    h = host(
        tmp_path,
        [brain],
        runtime=runtime,
        model=ScriptedModel({("llm:0",): response("go")}),
        extensions=[ledger],
        validator=JsonSchemaValidator(),
    )
    result = (await h.start("t", "test", "task", max_cost_usd=0.01)).result
    assert (result.status, result.error) == ("stopped", SPENT)
    assert result.side_effects == [
        SideEffect(path=("tool:1.0",), tool="record", status="done")
    ]


async def test_a_brain_that_gives_up_keeps_its_usage_and_side_effects(tmp_path):
    record = spec("record", risk="write")
    gave_up = [Done(answer="half", error="answer retries spent")]
    brain = ScriptBrain(
        [llm(0), [call("record", effect_id="tool:1.0")], gave_up], tools=[record]
    )
    h = host(
        tmp_path,
        [brain],
        model=ScriptedModel({("llm:0",): response("go")}),
        extensions=[LedgerExtension(SQLiteLedgerStore(tmp_path / "harness.sqlite"))],
        validator=JsonSchemaValidator(),
    )
    result = (await h.start("t", "test", "task")).result
    assert (result.status, result.error) == ("failed", "answer retries spent")
    assert result.usage == USAGE
    assert result.side_effects == [
        SideEffect(path=("tool:1.0",), tool="record", status="done")
    ]


# Durable hosts keep the run's cap and count the same after a pause or a kill.


async def test_the_run_cap_survives_a_pause(tmp_path):
    gated = spec("send", requires_approval=True)
    brain = ScriptBrain(
        [llm(0), [call("send", effect_id="tool:1.0")], llm(2), llm(3)], tools=[gated]
    )
    db = tmp_path / "harness.sqlite"
    script = {(f"llm:{n}",): response("x") for n in (0, 2, 3)}
    model = ScriptedModel(script)
    h = host(
        tmp_path,
        [brain],
        runtime="langgraph",
        model=model,
        extensions=[ApprovalsExtension(SQLiteApprovalStore(db))],
        validator=JsonSchemaValidator(),
    )
    paused = await h.start("t", "test", "task", max_cost_usd=0.02)
    answers = {
        r.approval_id: Decision(approved=True, args_hash=r.args_hash, approver="mi")
        for r in paused.requests
    }
    result = (await h.resume("t", answers)).result
    assert (result.status, result.error) == ("stopped", SPENT)
    assert result.usage.cost_usd == 2 * PRICE
    assert paths(model) == [("llm:0",), ("llm:2",)]


@pytest.mark.crash
def test_a_killed_capped_run_resumes_under_its_cap(tmp_path):
    driver = "tests.unit.cost_driver"
    assert run_module(driver, tmp_path, "start", crash="after_llm:/llm:2") is None
    resumed = run_module(driver, tmp_path, "resume")
    result = AgentResult.model_validate(resumed["result"])
    assert (result.status, result.error) == ("stopped", SPENT)
    # The killed call is charged before llm:2 would call again (ADR 0062): at
    # the basis, llm:0's 0.01, it spends the cap, so the call never runs twice.
    assert result.usage.cost_usd == 2 * PRICE
    log = (tmp_path / "executions.log").read_text().splitlines()
    assert log == ["llm /llm:0", "llm /llm:2"]


@pytest.mark.crash
def test_a_kill_with_budget_left_charges_the_lost_call_and_goes_on(tmp_path):
    driver = "tests.unit.cost_driver"
    killed = run_module(driver, tmp_path, "start", "0.05", crash="after_llm:/llm:2")
    assert killed is None
    resumed = run_module(driver, tmp_path, "resume")
    result = AgentResult.model_validate(resumed["result"])
    assert result.status == "done"
    # llm:2 ran twice and is counted twice: once as its answer, once as the lost
    # call, charged at the basis. What was billed is what was counted.
    assert result.usage.cost_usd == 4 * PRICE
    log = (tmp_path / "executions.log").read_text().splitlines()
    assert log == ["llm /llm:0", "llm /llm:2", "llm /llm:2", "llm /llm:4"]
