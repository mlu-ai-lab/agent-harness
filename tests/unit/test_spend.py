"""F8 regressions through the public guard, hosts and pinned stores."""

from datetime import UTC, datetime
from decimal import Decimal

import pytest

from agents.toolloop import ToolLoopBrain
from contract.spend import SpendLimit
from kernel.context import RunContext
from kernel.effects import Choice, Usage
from kernel.ids import RunScope
from kernel.ports import Finished, Paused
from ports.harness import harness_spend_store
from tests.harness import approval_host
from tests.support import (
    PRICE,
    ScriptedModel,
    backends,
    final,
    postgres_schema,
    response,
    run_module,
    spec,
)

ACTOR = RunContext(user_id="alice", tenant_id="example")
LIMIT = SpendLimit(scope="user", window="day", usd=PRICE)
SCOPE = RunScope(thread_id="t", run_id="r", path=("llm:0",))


@pytest.mark.parametrize("tmp_stores", backends(None), indirect=True)
async def test_spend_counters_and_tokens_keep_their_tenant(tmp_stores):
    from features.spend import SpendLimits
    from runtimes.wiring import Backend
    from tests.server import rows

    database = tmp_stores.database
    guard = SpendLimits([LIMIT], Backend(database).spend)
    for tenant in ("first", "second"):
        actor = ACTOR.model_copy(update={"tenant_id": tenant})
        scope = SCOPE.model_copy(update={"run_id": tenant})
        await guard.charge(scope, actor, Usage(cost_usd=PRICE), attempt=1)
        await guard.allow(tenant, actor, "user:day", PRICE)

    markers = "spend_dedup" if tmp_stores.backend == "postgres" else "spend_tokens"
    for table in ("spend_counters", markers):
        assert {row[0] for row in rows(database, table, ["tenant_id"])} == {
            "first",
            "second",
        }


@pytest.mark.crash
def test_postgres_spend_recovers_a_committed_charge_and_allowance(tmp_path):
    from tests.spend_limits_scenario import ANSWER

    scenario = "tests.spend_limits_scenario"
    with postgres_schema() as database:
        assert (
            run_module(
                scenario, tmp_path, "start", database, crash="after_charge:llm:1"
            )
            is None
        )
        paused = run_module(scenario, tmp_path, "allow", database)
        assert len(paused["questions"]) == 1
        assert (
            run_module(scenario, tmp_path, "allow", database, crash="after_allow")
            is None
        )
        done = run_module(scenario, tmp_path, "allow", database)

    result = done["status"]["result"]
    assert (result["status"], result["answer"], done["questions"]) == (
        "done",
        ANSWER,
        [],
    )
    assert Decimal(done["spent"]) == Decimal(result["usage"]["cost_usd"]) == 5 * PRICE


async def test_a_ceiling_takes_priority_over_another_windows_question(fake_clock):
    from features.spend import SpendLimits

    hard = SpendLimit(scope="tenant", window="month", usd=PRICE, ceiling=PRICE)
    guard = SpendLimits([LIMIT, hard], harness_spend_store(), clock=fake_clock)
    await guard.charge(SCOPE, ACTOR, Usage(cost_usd=PRICE), attempt=1)
    assert (await guard.check(SCOPE, ACTOR)).verdict == "stop"


async def test_another_runs_charge_can_reach_the_ceiling_while_paused(tmp_path):
    from features.spend import SpendLimits
    from tests.support import Tools

    guard = SpendLimits([LIMIT], harness_spend_store())
    tick = spec("tick")
    model = ScriptedModel(
        {
            ("llm:0",): response(calls=[("c0", "tick", {"value": "a"})]),
            ("llm:1",): final("done"),
        }
    )
    host = approval_host(
        tmp_path,
        [ToolLoopBrain("lead", "Count.", [tick])],
        model=model,
        tools=Tools("ok"),
        spend=guard,
    )
    paused = await host.start("thread", "lead", "Count.", context=ACTOR)
    assert isinstance(paused, Paused)
    [question] = paused.requests
    await guard.charge(SCOPE, ACTOR, Usage(cost_usd=PRICE), attempt=1)
    stopped = await host.resume(
        "thread", {question.question_id: Choice(option_id="allow", answerer="test")}
    )
    assert isinstance(stopped, Finished)
    assert (stopped.result.status, stopped.result.error) == (
        "stopped",
        "spend limit reached",
    )
    assert len(model.requests) == 1


async def test_spend_bounds_each_agent_to_one_in_flight_model_call(tmp_path):
    from features.spend import SpendLimits
    from kernel.effects import CallLLM
    from tests.harness import host
    from tests.support import ScriptBrain

    model = ScriptedModel({})
    brain = ScriptBrain(
        [[CallLLM(effect_id=f"llm:{i}", messages=[]) for i in range(2)]]
    )
    runtime = host(
        tmp_path,
        [brain],
        model=model,
        spend=SpendLimits([LIMIT], harness_spend_store()),
    )
    done = await runtime.start("thread", "test", "Count.", context=ACTOR)
    assert isinstance(done, Finished) and done.result.status == "failed"
    assert "one model call per batch" in (done.result.error or "")
    assert model.requests == []


async def test_user_window_is_tenant_local_and_override_sets_default_allowance(
    fake_clock,
):
    from features.spend import SpendLimits

    override = LIMIT.model_copy(update={"overrides": {"alice": 2 * PRICE}})
    guard = SpendLimits([override], harness_spend_store(), clock=fake_clock)
    await guard.charge(SCOPE, ACTOR, Usage(cost_usd=2 * PRICE), attempt=1)
    check = await guard.check(SCOPE, ACTOR)
    assert (check.verdict, check.allow_usd) == ("ask", PRICE)
    other = ACTOR.model_copy(update={"tenant_id": "another"})
    assert (await guard.check(SCOPE, other)).verdict == "ok"


async def test_answer_after_midnight_cannot_grant_allowance_to_the_new_day(
    tmp_path, fake_clock
):
    from contract.sqlite import SQLiteSpendStore
    from features.spend import SpendLimits
    from tests.support import Tools

    fake_clock.set(datetime(2026, 12, 31, 23, 59, tzinfo=UTC).timestamp())
    guard = SpendLimits(
        [LIMIT], SQLiteSpendStore(tmp_path / "harness.sqlite"), clock=fake_clock
    )
    tick = spec("tick")
    script = {
        ("llm:0",): response(calls=[("c0", "tick", {"value": "a"})]),
        ("llm:1",): response(calls=[("c1", "tick", {"value": "b"})]),
        ("llm:2",): final("done"),
    }
    host = approval_host(
        tmp_path,
        [ToolLoopBrain("lead", "Count.", [tick])],
        model=ScriptedModel(script),
        tools=Tools("ok"),
        spend=guard,
    )
    paused = await host.start("t", "lead", "Count.", context=ACTOR)
    assert isinstance(paused, Paused)
    fake_clock.set(datetime(2027, 1, 1, tzinfo=UTC).timestamp())
    [old] = paused.requests
    paused = await host.resume(
        "t", {old.question_id: Choice(option_id="allow", answerer="test")}
    )
    assert isinstance(paused, Paused)
    [new] = paused.requests
    assert new.question_id == "llm:2/spend:2"
    done = await host.resume(
        "t", {new.question_id: Choice(option_id="stop", answerer="test")}
    )
    assert isinstance(done, Finished) and done.result.error == "spend limit reached"


@pytest.mark.parametrize("bad", ["NaN", "Infinity", "0", "-1"])
def test_limit_rejects_unsafe_amounts(bad):
    with pytest.raises(ValueError):
        SpendLimit(scope="user", window="day", usd=Decimal(bad))


async def test_direct_allowance_retry_does_not_refill_a_different_period(fake_clock):
    from features.spend import SpendLimits

    guard = SpendLimits([LIMIT], harness_spend_store(), clock=fake_clock)
    fake_clock.set(datetime(2026, 12, 31, tzinfo=UTC).timestamp())
    await guard.allow("question-a", ACTOR, "user:day", PRICE)
    fake_clock.set(datetime(2027, 1, 1, tzinfo=UTC).timestamp())
    await guard.allow("question-a", ACTOR, "user:day", PRICE)
    await guard.charge(SCOPE, ACTOR, Usage(cost_usd=PRICE), attempt=1)
    assert (await guard.check(SCOPE, ACTOR)).verdict == "ask"
    fake_clock.set(datetime(2027, 1, 2, tzinfo=UTC).timestamp())
    await guard.charge(SCOPE, ACTOR, Usage(cost_usd=PRICE), attempt=1)
    assert await guard.spent(ACTOR, "user:day") == 0


def test_cli_spend_configuration_survives_a_new_harness(tmp_path, monkeypatch, capsys):
    import json

    from agents import cli

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli.getpass, "getuser", lambda: "test-user")
    monkeypatch.setenv(
        "HARNESS_SPEND", '[{"scope":"user","window":"day","usd":"0.01"}]'
    )
    agents = tmp_path / "agents"
    agents.mkdir()
    (agents / "lead.md").write_text("---\ndescription: Count\n---\nCount.\n")
    model = ScriptedModel({("llm:0",): final("done")})
    assert cli.main(["lead", "Count.", "--json"], model=model) == 0
    capsys.readouterr()
    assert cli.main(["lead", "Count.", "--thread", "cli", "--json"], model=model) == 2
    output = json.loads(capsys.readouterr().out)
    [question] = output["requests"]
    assert (
        cli.resume(
            ["cli", "--answer", question["question_id"], "stop", "--json"], model=model
        )
        == 3
    )
    assert json.loads(capsys.readouterr().out)["reason"] == "spend"
    assert len(model.requests) == 1


@pytest.mark.parametrize("option", ["allow", "stop"])
async def test_spend_replay_uses_the_recorded_result_without_a_live_guard(
    option, tmp_path, monkeypatch
):
    from agents.harness import Harness
    from agents.tools import tool
    from features.spend import SpendLimits

    @tool
    def tick(value: str) -> str:
        """Count a tick."""
        return value

    script = {
        ("llm:0",): response(calls=[("c0", "tick", {"value": "a"})]),
        ("llm:1",): final("done"),
    }
    model = ScriptedModel(script)
    brain = ToolLoopBrain("lead", "Count.", [tick])
    harness = Harness(
        [brain],
        home=tmp_path,
        model=model,
        runtime="langgraph",
        tools=[tick],
        spend=[LIMIT],
    )
    paused = await harness.run("lead", "Count.", context=ACTOR)
    assert isinstance(paused, Paused)
    [question] = paused.requests
    answer = {question.question_id: Choice(option_id=option, answerer="test")}
    if option == "stop":
        without_spend = Harness(
            [brain], home=tmp_path, model=model, runtime="langgraph", tools=[tick]
        )
        with pytest.raises(RuntimeError, match="requires its spend limits"):
            await without_spend.resume(paused, answer)
    done = await harness.resume(paused, answer)
    assert isinstance(done, Finished)

    async def no_live_spend(*args, **kwargs):
        pytest.fail("Replay went to the live spend guard")

    for method in ("check", "charge", "allow"):
        monkeypatch.setattr(SpendLimits, method, no_live_spend)
    replay = await harness.replay(done.run_id)
    assert replay.live_calls == 0 and replay.first_divergence is None
    assert replay.result.status == done.result.status
    assert replay.result.answer == done.result.answer
    assert replay.result.error == done.result.error


async def test_capped_spend_cancellation_uses_the_admitted_period_and_replays(
    tmp_path, fake_clock
):
    import asyncio

    from agents.harness import Harness
    from contract.spend import SpendGuard
    from features.spend import SpendLimits
    from runtimes.langgraph import LangGraphHost
    from runtimes.wiring import Backend
    from tests.blocks import agent_files
    from tests.server import Gate
    from tests.spec.test_mid_run_input import GatedModel
    from tests.spec.test_spend_limits import LEAD, tallies, tally_tool

    midnight = datetime(2027, 1, 1, tzinfo=UTC).timestamp()
    fake_clock.set(midnight - 1)
    held = Gate()
    model = GatedModel(tallies(2), gates={("llm:1",): held})
    options = dict(
        model=model, tools=[tally_tool()], runtime="langgraph", home=tmp_path / "home"
    )
    files = agent_files(tmp_path, {"lead": LEAD})
    limit = LIMIT.model_copy(update={"usd": 2 * PRICE})
    harness = Harness.from_dir(files, spend=[limit], **options)
    backend = Backend(harness.database)
    guard: SpendGuard = SpendLimits([limit], backend.spend, clock=fake_clock)
    assert isinstance(harness.host, LangGraphHost)
    harness.host.spend = guard
    running = asyncio.create_task(
        harness.run("lead", "Count.", thread="t", context=ACTOR, max_cost_usd=3 * PRICE)
    )
    try:
        await asyncio.wait_for(held.entered.wait(), 5)
        fake_clock.set(midnight)
        await harness.host.cancel("t")
        done = await asyncio.wait_for(asyncio.shield(running), 5)
    finally:
        held.open()
        await asyncio.gather(running, return_exceptions=True)

    assert isinstance(done, Finished)
    assert (done.result.status, done.result.error) == ("stopped", "cancelled")
    assert done.result.usage.cost_usd == 2 * PRICE
    assert [(request.path) for request in model.requests] == [("llm:0",), ("llm:1",)]
    cancelled = RunScope(thread_id="t", run_id=done.run_id, path=("llm:1",))
    assert backend.marks.count(cancelled) == 0
    assert await guard.spent(ACTOR, "user:day") == 0
    fake_clock.set(midnight - 1)
    assert await guard.spent(ACTOR, "user:day") == 2 * PRICE

    detached = Harness.from_dir(files, **options)
    replay = await detached.replay(done.run_id)
    assert replay.live_calls == 0 and replay.first_divergence is None
    assert replay.result == done.result
    assert await guard.spent(ACTOR, "user:day") == 2 * PRICE
