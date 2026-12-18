"""U77 and U78 (M3, #223): spend limits per user and tenant, per UTC day and month
(F8, ADR 0113).

Every scripted model call costs PRICE ($0.01). U77 counts with `SpendLimits` on
`spend_store` (SQLite, and Harness's PostgresSpendStore on a fresh schema) and
`fake_clock`, read back through `SpendLimits.spent(context, window)`; U78 pauses
on LangGraph through `Harness(spend=[...])`. A spend question's id is
`<model effect id>/spend:<n>` with options "allow" and "stop" (ADR 0113, 0117).
"""

from datetime import UTC, datetime
from decimal import Decimal

import pytest

from agents.cli import result as run_json
from agents.harness import Harness
from agents.toolloop import ToolLoopBrain
from contract.spend import SpendEntry, SpendLimit
from features.spend import SpendLimits
from kernel.context import RunContext
from kernel.effects import ApprovalRequest, Choice, Question, Usage
from kernel.ids import RunScope
from kernel.ports import Finished, Paused
from runtimes.wiring import Backend
from tests.blocks import agent_files
from tests.harness import host
from tests.support import PRICE, ScriptedModel, Tools, final, response, spec, stub_xfail

pytestmark = stub_xfail("#223")

ALICE = RunContext(user_id="alice", tenant_id="acme")
BOB = RunContext(user_id="bob", tenant_id="acme")
CAROL = RunContext(user_id="carol", tenant_id="globex")
WINDOWS = ("user:day", "user:month", "tenant:day", "tenant:month")
LIMITS = [
    SpendLimit(scope=scope, window=window, usd=Decimal(100))
    for scope in ("user", "tenant")
    for window in ("day", "month")
]
COUNT = spec("count")
BOTH = [
    pytest.param("sqlite", id="sqlite"),
    pytest.param("postgres", id="postgres"),
]


def at(*args):
    return datetime(*args, tzinfo=UTC).timestamp()


def counter(calls=3):
    """A brain that makes `calls` model calls: count, count, ..., answer."""
    return ToolLoopBrain("lead", "Count.", [COUNT])


def counting_script(calls=3):
    steps = {
        (f"llm:{n}",): response(calls=[(f"call_{n}", "count", {"value": "x"})])
        for n in range(calls - 1)
    }
    steps[(f"llm:{calls - 1}",)] = final("counted")
    return steps


async def run(tmp_path, guard, context, *, thread, calls=3, runtime="plain"):
    h = host(
        tmp_path / thread,
        [counter()],
        runtime=runtime,
        model=ScriptedModel(counting_script(calls)),
        tools=Tools("ok"),
        spend=guard,
    )
    return await h.start(thread, "lead", "Count.", context=context)


# ---- U77: accounting --------------------------------------------------------------


@pytest.mark.parametrize("spend_store", BOTH, indirect=True)
async def test_U77_each_call_is_added_once_to_every_matching_window(
    tmp_path, spend_store, fake_clock
):
    fake_clock.set(at(2026, 12, 10, 12))
    guard = SpendLimits(LIMITS, spend_store, clock=fake_clock)
    done = await run(tmp_path, guard, ALICE, thread="a1")
    assert isinstance(done, Finished) and done.result.status == "done"
    for window in WINDOWS:
        assert await guard.spent(ALICE, window) == 3 * PRICE, window
    await run(tmp_path, guard, BOB, thread="b1", calls=2)
    await run(tmp_path, guard, CAROL, thread="c1", calls=1)
    assert await guard.spent(BOB, "user:day") == 2 * PRICE
    assert await guard.spent(ALICE, "user:day") == 3 * PRICE  # users apart
    assert await guard.spent(BOB, "tenant:day") == 5 * PRICE  # one tenant, shared
    assert await guard.spent(CAROL, "tenant:month") == PRICE  # tenants apart
    assert await guard.spent(CAROL, "user:month") == PRICE


@pytest.mark.parametrize("spend_store", BOTH, indirect=True)
async def test_U77_windows_roll_at_utc_day_and_month_boundaries(
    tmp_path, spend_store, fake_clock
):
    fake_clock.set(at(2026, 12, 31, 23, 30))
    guard = SpendLimits(LIMITS, spend_store, clock=fake_clock)
    await run(tmp_path, guard, ALICE, thread="a1")
    assert await guard.spent(ALICE, "user:day") == 3 * PRICE
    fake_clock.set(at(2027, 1, 1, 0, 30))  # an hour later: a new day and month
    assert await guard.spent(ALICE, "user:day") == 0
    assert await guard.spent(ALICE, "tenant:month") == 0
    await run(tmp_path, guard, ALICE, thread="a2", calls=1)
    fake_clock.set(at(2027, 1, 2, 9))
    assert await guard.spent(ALICE, "user:day") == 0
    assert await guard.spent(ALICE, "user:month") == PRICE


@pytest.mark.parametrize("spend_store", BOTH, indirect=True)
async def test_U77_a_charge_for_the_same_step_and_attempt_counts_once(
    spend_store, fake_clock
):
    guard = SpendLimits(LIMITS, spend_store, clock=fake_clock)
    scope = RunScope(thread_id="t", run_id="r", path=("llm:0",))
    cost = Usage(input=100, output=20, cost_usd=PRICE)
    await guard.charge(scope, ALICE, cost, attempt=1)
    await guard.charge(scope, ALICE, cost, attempt=1)  # the step re-ran
    assert await guard.spent(ALICE, "user:day") == PRICE
    lost = Usage(input=100, output=20, cost_usd=PRICE * 2)  # with a lost-call charge
    await guard.charge(scope, ALICE, lost, attempt=2)  # a new attempt adds
    assert await guard.spent(ALICE, "user:day") == 3 * PRICE
    other = scope.model_copy(update={"path": ("llm:1",)})
    await guard.charge(other, ALICE, cost, attempt=1)
    assert await guard.spent(ALICE, "tenant:month") == 4 * PRICE


@pytest.mark.parametrize("spend_store", BOTH, indirect=True)
async def test_U77_the_store_applies_an_entry_token_once(spend_store):
    entry = SpendEntry(
        key="user:alice:day:2026-12-10", usd=PRICE, requests=1, token="t1"
    )
    first = await spend_store.add_many([entry])
    again = await spend_store.add_many([entry])
    assert first[entry.key].usd == again[entry.key].usd == PRICE
    assert again[entry.key].requests == 1
    untokened = entry.model_copy(update={"token": None})
    await spend_store.add_many([untokened, untokened])  # a reconciler's deltas add
    totals = await spend_store.get_many([entry.key, "never:written"])
    assert totals[entry.key].usd == 3 * PRICE
    assert totals["never:written"].usd == 0 and totals["never:written"].requests == 0


async def test_U77_a_limit_whose_scope_id_the_context_lacks_fails_closed(
    tmp_path, fake_clock
):
    from contract.sqlite import SQLiteSpendStore

    tenant_only = [SpendLimit(scope="tenant", window="day", usd=Decimal(1))]
    guard = SpendLimits(
        tenant_only, SQLiteSpendStore(tmp_path / "s.sqlite"), clock=fake_clock
    )
    model = ScriptedModel(counting_script(1))
    h = host(tmp_path, [counter()], model=model, tools=Tools("ok"), spend=guard)
    try:
        status = await h.start(
            "t1", "lead", "Count.", context=RunContext(user_id="alice")
        )
    except Exception as refused:
        assert "tenant" in str(refused)
    else:
        assert isinstance(status, Finished) and status.result.status == "failed"
        assert "tenant" in (status.result.error or "")
    assert model.requests == []  # no model call started


async def test_U77_a_replay_adds_nothing(tmp_path):
    h = spend_harness(tmp_path, tallies(3), limits=LIMITS, tools=[tally_tool()])
    done = await h.run("lead", "Count.", thread="t1", context=ALICE)
    assert isinstance(done, Finished) and done.result.answer == "tallied"
    guard = SpendLimits(LIMITS, Backend(h.database).spend)
    assert await guard.spent(ALICE, "user:day") == 3 * PRICE
    report = await h.replay(done.run_id)
    assert report.first_divergence is None and report.live_calls == 0
    assert await guard.spent(ALICE, "user:day") == 3 * PRICE


# ---- U78: the pause ------------------------------------------------------------------

DAY = SpendLimit(
    scope="user", window="day", usd=Decimal("0.02")
)  # ceiling 0.04, allow 0.01


def spend_harness(tmp_path, script, *, limits=(DAY,), files=None, tools=()):
    return Harness.from_dir(
        agent_files(tmp_path, files or {"lead": LEAD}),
        model=ScriptedModel(script),
        tools=list(tools),
        runtime="langgraph",
        home=tmp_path / "home",
        spend=list(limits),
    )


LEAD = """---
description: Counts
tools: [tally]
---
Count.
"""


def tally_tool():
    from agents.tools import tool

    @tool
    def tally(value: str) -> str:
        """Tally a value."""
        return "tallied " + value

    return tally


def tallies(n):
    steps = {
        (f"llm:{i}",): response(calls=[(f"call_{i}", "tally", {"value": str(i)})])
        for i in range(n - 1)
    }
    steps[(f"llm:{n - 1}",)] = final("tallied")
    return steps


def allow(question):
    return {question.question_id: Choice(option_id="allow", answerer="Mi")}


def spend_question(status):
    assert isinstance(status, Paused), status
    [question] = [r for r in status.requests if isinstance(r, Question)]
    return question


async def test_U78_at_the_limit_the_run_pauses_with_one_question(tmp_path):
    h = spend_harness(tmp_path, tallies(8), tools=[tally_tool()])
    paused = await h.run("lead", "Count.", thread="t1", context=ALICE)
    question = spend_question(paused)
    assert len(paused.requests) == 1
    assert question.question_id == "llm:2/spend:1"  # before the third call
    assert sorted(o.id for o in question.options) == ["allow", "stop"]
    text = question.text
    assert "user" in text and "day" in text
    assert "$0.02 of $0.02" in text  # spent of limit
    assert "$0.01" in text  # the allowance: half the limit
    assert paused.usage.cost_usd == 2 * PRICE


async def test_U78_allow_applies_once_and_the_next_pause_comes_when_it_is_spent(
    tmp_path,
):
    tally = tally_tool()
    h = spend_harness(tmp_path, tallies(8), tools=[tally])
    first = spend_question(await h.run("lead", "Count.", thread="t1", context=ALICE))
    resumed = await h.resume("t1", allow(first))
    second = spend_question(resumed)  # one more call ($0.01), then it asks again
    assert second.question_id == "llm:3/spend:2"
    assert resumed.usage.cost_usd == 3 * PRICE
    again = spend_harness(tmp_path, tallies(8), tools=[tally])  # another process
    stopped = await again.resume("t1", allow(second))
    # $0.04 is the ceiling (2x): the run stops with no question, allowed or not.
    assert isinstance(stopped, Finished)
    assert (stopped.result.status, stopped.result.error) == (
        "stopped",
        "spend limit reached",
    )
    assert stopped.result.usage.cost_usd == 4 * PRICE
    guard = SpendLimits([DAY], Backend(h.database).spend)
    assert await guard.spent(ALICE, "user:day") == 4 * PRICE


async def test_U78_stop_ends_the_run_stopped_and_just_run_says_spend(tmp_path):
    h = spend_harness(tmp_path, tallies(8), tools=[tally_tool()])
    question = spend_question(await h.run("lead", "Count.", thread="t1", context=ALICE))
    stopped = await h.resume(
        "t1", {question.question_id: Choice(option_id="stop", answerer="Mi")}
    )
    assert isinstance(stopped, Finished)
    assert (stopped.result.status, stopped.result.error) == (
        "stopped",
        "spend limit reached",
    )
    printed = run_json(stopped, "t1")
    assert (printed["status"], printed["reason"]) == ("stopped", "spend")


async def test_U78_the_hard_ceiling_stops_with_no_question(tmp_path):
    tight = SpendLimit(
        scope="tenant", window="day", usd=Decimal("0.02"), ceiling=Decimal("0.02")
    )
    h = spend_harness(tmp_path, tallies(8), limits=[tight], tools=[tally_tool()])
    stopped = await h.run("lead", "Count.", thread="t1", context=ALICE)
    assert isinstance(stopped, Finished)
    assert (stopped.result.status, stopped.result.error) == (
        "stopped",
        "spend limit reached",
    )
    assert stopped.result.usage.cost_usd == 2 * PRICE


async def test_U78_an_override_gives_one_user_their_own_limit(tmp_path):
    roomy = SpendLimit(
        scope="user", window="day", usd=Decimal("0.02"), overrides={"bob": Decimal(1)}
    )
    h = spend_harness(tmp_path, tallies(5), limits=[roomy], tools=[tally_tool()])
    done = await h.run("lead", "Count.", thread="t1", context=BOB)
    assert isinstance(done, Finished) and done.result.status == "done"
    paused = await h.run("lead", "Count.", thread="t2", context=ALICE)
    assert spend_question(paused).question_id == "llm:2/spend:1"


DELEGATING = {
    "lead": """---
description: Delegates
delegates: [gated, spender]
---
Delegate.
""",
    "gated": """---
description: Publishes
tools: [publish]
---
Publish.
""",
    "spender": """---
description: Tallies
tools: [tally]
---
Tally.
""",
}


async def test_U78_a_sub_agents_spend_question_joins_the_runs_one_pause(tmp_path):
    from agents.tools import tool

    @tool(risk="write", approval=True)
    def publish(text: str) -> str:
        """Publish a note."""
        return "published"

    script = {
        ("llm:0",): response(
            calls=[
                ("call_0", "ask_gated", {"task": "publish"}),
                ("call_1", "ask_spender", {"task": "tally"}),
            ]
        ),
        ("agent:0.0", "llm:0"): response(calls=[("call_0", "publish", {"text": "hi"})]),
        ("agent:0.0", "llm:1"): final("published"),
        **{
            ("agent:0.1", f"llm:{i}"): response(
                calls=[(f"call_{i}", "tally", {"value": str(i)})]
            )
            for i in range(6)
        },
        ("agent:0.1", "llm:6"): final("tallied"),
        ("llm:1",): final("done"),
    }
    limit = SpendLimit(scope="user", window="day", usd=Decimal("0.04"))
    h = spend_harness(
        tmp_path,
        script,
        limits=[limit],
        files=DELEGATING,
        tools=[publish, tally_tool()],
    )
    paused = await h.run("lead", "Go.", thread="t1", context=ALICE)
    assert isinstance(paused, Paused)
    kinds = sorted(type(r).__name__ for r in paused.requests)
    assert kinds == ["ApprovalRequest", "Question"]  # one pause, both requests
    question = spend_question(paused)
    assert question.question_id.startswith("agent:0.1/")
    assert question.question_id.endswith("/spend:1")
    [approval] = [r for r in paused.requests if isinstance(r, ApprovalRequest)]
    answers = {
        approval.approval_id: Harness.approve(approval, "Mi"),
        **allow(question),
    }
    done = await h.resume("t1", answers)
    while isinstance(done, Paused):  # each later spend question is allowed
        done = await h.resume("t1", allow(spend_question(done)))
    assert isinstance(done, Finished)
    assert done.result.status in ("done", "stopped")


async def test_U78_the_question_is_stored_and_expires_like_any_other(tmp_path):
    import time

    h = spend_harness(tmp_path, tallies(8), tools=[tally_tool()])
    before = time.time()
    question = spend_question(await h.run("lead", "Count.", thread="t1", context=ALICE))
    week = 7 * 24 * 3600  # a question's default time to live (F9)
    assert question.expires_at is not None
    assert before + week - 5 <= question.expires_at <= time.time() + week + 5
    # Stored: a fresh Harness (another process) still sees it as the open question.
    again = spend_harness(tmp_path, tallies(8), tools=[tally_tool()])
    resumed = await again.resume("t1", allow(question))
    assert not (
        isinstance(resumed, Paused)
        and question.question_id
        in {getattr(r, "question_id", None) for r in resumed.requests}
    )


async def test_U78_a_replay_serves_the_answer_with_no_pause(tmp_path):
    h = spend_harness(tmp_path, tallies(3), tools=[tally_tool()])
    question = spend_question(await h.run("lead", "Count.", thread="t1", context=ALICE))
    done = await h.resume("t1", allow(question))
    assert isinstance(done, Finished) and done.result.answer == "tallied"
    report = await h.replay(done.run_id)
    assert report.first_divergence is None and report.live_calls == 0
    assert report.result.answer == "tallied"
