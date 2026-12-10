"""DB1–DB8 (M1b): every store keeps the same promises on SQLite and on Postgres.

Each test runs once per backend through `tmp_stores` (ADR 0046); a second store
built on the same database stands in for a second connection or process.
"""

import asyncio
import threading

import psycopg
import pytest
from psycopg import sql

from agents.harness import Harness
from agents.tools import tool
from contract.fence import StaleFence, ThreadBusy
from contract.ledger import LedgerEntry, LedgerRecord
from contract.recording import RecordedDecision, RecordedRun, Recording
from kernel.brain import Pins, SkillPin
from kernel.effects import Decision, EffectResult, ToolSpec
from kernel.ids import RunScope
from kernel.ports import Paused
from kernel.version import VersionStamp
from tests.support import ScriptedModel, backends, final, response

THREAD, RUN = "thread-1", "run-1"


def scope(*path, thread=THREAD, run=RUN):
    return RunScope(thread_id=thread, run_id=run, path=tuple(path))


@pytest.mark.parametrize("tmp_stores", backends("#96"), indirect=True)
def test_DB1_ledger_store(tmp_stores):
    ledger, other = tmp_stores.ledger, tmp_stores.ledger
    assert ledger.get("k1") is None
    ledger.start("k1")
    assert other.get("k1") == LedgerEntry(status="started")
    with pytest.raises(KeyError):
        other.start("k1")
    done = EffectResult(effect_id="tool:0.0", value={"sent": 1})
    ledger.finish("k1", done)
    assert other.get("k1") == LedgerEntry(status="done", result=done)
    # A done entry is never overwritten or cleared (C1).
    other.finish("k1", EffectResult(effect_id="tool:0.0", value="again"))
    other.clear("k1")
    assert ledger.get("k1") == LedgerEntry(status="done", result=done)
    ledger.start("k2")
    other.clear("k2")
    assert ledger.get("k2") is None

    for key, path, tool_name in [
        ("a", ("agent:0.1", "tool:0.0"), "send"),
        ("b", ("agent:0.1", "tool:1.0"), "pay"),
        ("c", ("agent:0.10", "tool:0.0"), "other"),  # agent:0.1 is no prefix of it
        ("d", ("agent:0.1", "tool:2.0"), "never_started"),
    ]:
        ledger.record(key, scope(*path), tool_name)
    ledger.record("e", scope("agent:0.1", "tool:0.0", run="run-2"), "send")
    ledger.record("a", scope("agent:0.1", "tool:0.0"), "send")  # twice: no change
    for key in ("a", "b", "c", "e"):
        ledger.start(key)
    failed = EffectResult(effect_id="tool:1.0", error_kind="permanent", error="no")
    ledger.finish("b", failed)
    assert other.under(scope("agent:0.1")) == [
        LedgerRecord(
            path=("agent:0.1", "tool:0.0"),
            tool="send",
            entry=LedgerEntry(status="started"),
        ),
        LedgerRecord(
            path=("agent:0.1", "tool:1.0"),
            tool="pay",
            entry=LedgerEntry(status="done", result=failed),
        ),
    ]
    assert [r.path for r in other.under(scope())] == [
        ("agent:0.1", "tool:0.0"),
        ("agent:0.1", "tool:1.0"),
        ("agent:0.10", "tool:0.0"),
    ]


@pytest.mark.parametrize("tmp_stores", backends("#96"), indirect=True)
def test_DB2_approval_store(tmp_stores):
    approvals, other = tmp_stores.approvals, tmp_stores.approvals
    gated = scope("agent:0.1", "tool:0.0")
    decision = Decision(approved=True, args_hash="h" * 64, approver="Mi", message="ok")
    approvals.put(gated, decision)
    assert other.get(gated) == decision
    assert other.get(scope("agent:0.1", "tool:0.0", run="run-2")) is None
    assert other.get(scope("agent:0.1", "tool:1.0")) is None
    assert other.get(scope("agent:0.1", "tool:0.0", thread="thread-2")) is None
    other.put(gated, Decision(approved=False, args_hash="x" * 64, approver="Eve"))
    assert approvals.get(gated) == decision


@pytest.mark.parametrize("tmp_stores", backends("#96"), indirect=True)
def test_DB3_pin_store_keeps_skills_and_mcp_tool_lists(tmp_stores):
    pins_store, other = tmp_stores.pins, tmp_stores.pins
    tool_spec = ToolSpec(
        name="lookup",
        description="Look up",
        input_schema={"type": "object", "properties": {"q": {"type": "string"}}},
        risk="write",
    )
    pins = Pins(
        skills={
            "funnel": SkillPin(
                name="funnel",
                description="Decompose",
                version="v1",
                trusted=True,
                files={"SKILL.md": "Method v1", "references/cuts.md": "cuts"},
            )
        },
        mcp={"fake": [tool_spec]},
    )
    at = scope("agent:0.0", "pin")
    assert pins_store.get(at) is None
    pins_store.put(at, pins)
    assert other.get(at) == pins
    other.put(at, Pins())
    assert pins_store.get(at) == pins
    assert other.get(scope("agent:0.0", "pin", run="run-2")) is None


@pytest.mark.parametrize("tmp_stores", backends("#96"), indirect=True)
def test_DB4_attempt_store_counts_across_connections(tmp_stores):
    attempts = tmp_stores.attempts
    step = scope("agent:0.0", "llm:0")
    assert [attempts.increment(step) for _ in range(3)] == [1, 2, 3]
    assert attempts.increment(scope("agent:0.0", "llm:1")) == 1
    assert attempts.increment(scope("agent:0.0", "llm:0", run="run-2")) == 1

    shared, per_writer = scope("tool:0.0"), 25
    counts: list[int] = []
    lock = threading.Lock()

    def writer():
        store = tmp_stores.attempts  # its own connection
        got = [store.increment(shared) for _ in range(per_writer)]
        with lock:
            counts.extend(got)

    threads = [threading.Thread(target=writer) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(counts) == list(range(1, 2 * per_writer + 1))


@pytest.mark.parametrize("tmp_stores", backends("#96"), indirect=True)
def test_DB5_outbox_store_dedupes_and_never_hides_a_commit(tmp_stores):
    outbox = tmp_stores.events
    first = outbox.append("key-1", {"type": "A", "n": 1})
    assert outbox.append("key-1", {"type": "A", "n": 99}) == first
    second = outbox.append("key-2", {"type": "B", "n": 2})
    assert second == first + 1
    assert tmp_stores.events.read(0) == [{"type": "A", "n": 1}, {"type": "B", "n": 2}]
    assert tmp_stores.events.read(first) == [{"type": "B", "n": 2}]

    # Writers commit concurrently, in any order, while a reader tails the outbox the
    # way a UI does: it has seen n events, so it reads after n. It must miss none.
    writers, each = 4, 40
    done = threading.Event()
    tailed: list[dict] = []

    def write(w):
        store = tmp_stores.events
        for i in range(each):
            store.append(f"w{w}-{i}", {"type": "W", "w": w, "i": i})

    def tail():
        store = tmp_stores.events
        while True:
            finished = done.is_set()
            tailed.extend(store.read(len(tailed) + 2))
            if finished:
                return

    reader = threading.Thread(target=tail)
    reader.start()
    threads = [threading.Thread(target=write, args=(w,)) for w in range(writers)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    done.set()
    reader.join()
    everything = tmp_stores.events.read(2)
    assert len(everything) == writers * each
    assert tailed == everything  # nothing missed, nothing repeated, same order
    for w in range(writers):
        assert [e["i"] for e in everything if e["w"] == w] == list(range(each))


@pytest.mark.parametrize("tmp_stores", backends("#96"), indirect=True)
def test_DB6_recording_store_and_run_records(tmp_stores):
    recordings, other = tmp_stores.recordings, tmp_stores.recordings

    def recording(path, attempt, result, *, run=RUN):
        return Recording(
            thread_id=THREAD,
            run_id=run,
            path=path,
            attempt=attempt,
            kind="model" if path[-1].startswith("llm") else "tool",
            request_hash="r" * 64,
            result=result,
        )

    for item in [
        recording(("tool:0.1",), 1, "t"),
        recording(("llm:0",), 2, {"m": 2}),
        recording(("llm:0",), 1, {"m": 1}),
        recording(("agent:0.0", "llm:0"), 1, ["a"]),
        recording(("llm:0",), 1, "other run", run="run-2"),
    ]:
        recordings.put(item)
    other.put(recording(("llm:0",), 1, "rewritten"))  # idempotent per key
    assert other.run(RUN) == [
        recording(("agent:0.0", "llm:0"), 1, ["a"]),
        recording(("llm:0",), 1, {"m": 1}),
        recording(("llm:0",), 2, {"m": 2}),
        recording(("tool:0.1",), 1, "t"),
    ]

    started = RecordedRun(
        thread_id=THREAD, run_id=RUN, agent="lead", task="Go", max_cost_usd=0.5
    )
    assert recordings.started(RUN) is None
    recordings.begin(started)
    other.begin(started.model_copy(update={"task": "Rewritten"}))
    assert other.started(RUN) == started
    gated = ("agent:0.1", "tool:0.0")
    stale = RecordedDecision(  # an ask that went stale, asked again under the next id
        thread_id=THREAD,
        run_id=RUN,
        path=gated,
        approval_id="agent:0.1/tool:0.0/ask:0",
        args_hash="h" * 64,
        decision=None,
    )
    decided = stale.model_copy(
        update={
            "approval_id": "agent:0.1/tool:0.0/ask:1",
            "decision": Decision(approved=True, args_hash="h" * 64, approver="Mi"),
        }
    )
    recordings.decide(stale)
    recordings.decide(decided)
    other.decide(
        decided.model_copy(
            update={"decision": Decision(approved=False, args_hash="x", approver="E")}
        )
    )
    assert other.decisions(RUN) == [stale, decided]  # in the order recorded
    assert other.decisions("run-2") == []


def stamp(agent, prompt="p"):
    return VersionStamp(
        agent=agent,
        prompt_hash=prompt,
        model=None,
        tool_schemas={},
        skills={},
        state_version=1,
    )


@pytest.mark.parametrize("tmp_stores", backends("#97", sqlite="#97"), indirect=True)
def test_DB7_langgraph_host_tables(tmp_stores):
    stamps, other = tmp_stores.stamps, tmp_stores.stamps
    assert stamps.latest(THREAD) is None
    assert stamps.waiting(THREAD) == []
    stamps.begin(THREAD, RUN)
    root, child = scope(), scope("agent:0.0")
    stamps.put(root, 0, stamp("lead"))
    stamps.put(child, 0, stamp("helper"))
    stamps.put(child, 1, stamp("helper", "p2"))
    other.put(child, 1, stamp("helper", "p2"))  # idempotent per index
    assert other.latest(THREAD) == (
        RUN,
        {(): [stamp("lead")], ("agent:0.0",): [stamp("helper"), stamp("helper", "p2")]},
    )
    stamps.paused(THREAD, [("agent:0.1", "tool:0.0/ask:0"), ("tool:0.2/ask:0",)])
    assert other.waiting(THREAD) == [
        ("agent:0.1", "tool:0.0/ask:0"),
        ("tool:0.2/ask:0",),
    ]
    stamps.paused(THREAD, [])  # a segment runs: a kill leaves no one waiting
    assert other.waiting(THREAD) == []
    other.begin(THREAD, "run-2")  # the thread's next run starts with no stamps
    assert stamps.latest(THREAD) == ("run-2", {})
    assert stamps.latest("thread-2") is None

    segments, more = tmp_stores.segments, tmp_stores.segments
    assert segments.first(THREAD) == 0
    assert [more.next(THREAD), segments.next(THREAD)] == [1, 2]
    assert more.first(THREAD) == 0  # a new run starts again at 0
    assert segments.first("thread-2") == 0

    answers, later = tmp_stores.answers, tmp_stores.answers
    yes = Decision(approved=True, args_hash="h" * 64, approver="Mi")
    open_ids = {"tool:0.0/ask:0": "i1", "tool:0.1/ask:0": "i2"}
    wire = yes.model_dump(mode="json")
    assert answers.deliver(THREAD, open_ids, {"tool:0.0/ask:0": yes}, 10.0) == {
        "tool:0.0/ask:0": (wire, 10.0)
    }
    # Kept, with its first arrival time, until its question closes; an untyped
    # answer is never saved.
    untyped = {"tool:0.1/ask:0": {"approved": "yes"}}
    assert later.deliver(THREAD, open_ids, untyped, 20.0) == {
        "tool:0.0/ask:0": (wire, 10.0)
    }
    assert later.deliver(THREAD, {"tool:0.1/ask:0": "i2"}, {}, 30.0) == {}
    assert answers.deliver(THREAD, open_ids, {}, 40.0) == {}


@pytest.mark.parametrize("tmp_stores", backends("#98", sqlite="#98"), indirect=True)
def test_DB8_one_holder_per_thread_and_tokens_grow(tmp_stores):
    first, second = tmp_stores.lock, tmp_stores.lock
    fence = first.acquire(THREAD)
    assert fence.thread_id == THREAD
    with pytest.raises(ThreadBusy):
        second.acquire(THREAD)
    other = second.acquire("thread-2")  # another thread is free
    first.release(fence)
    again = second.acquire(THREAD)
    assert again.token == fence.token + 1
    second.release(again)
    assert first.acquire(THREAD).token == fence.token + 2
    second.release(other)


def blocking_harness(tmp_path, url):
    """A LangGraph harness whose write tool waits for the test inside its step."""
    entered, release = asyncio.Event(), asyncio.Event()

    @tool(risk="write")
    async def send(value: str) -> str:
        """Send a value."""
        entered.set()
        await release.wait()
        return "sent " + value

    model = ScriptedModel(
        {
            ("llm:0",): response(calls=[("call_0", "send", {"value": "x"})]),
            ("llm:1",): final("done"),
        }
    )
    harness = Harness(
        [lead_file(tmp_path)],
        model=model,
        tools=[send],
        runtime="langgraph",
        home=tmp_path / "home",
        database=url,
    )
    return harness, entered, release


def lead_file(tmp_path):
    path = tmp_path / "lead.md"
    path.write_text("---\ndescription: Sends\ntools: [send]\n---\nSend x.\n")
    return path


def rows(url):
    """Every row of every table in the URL's schema, checkpoints included."""
    with psycopg.connect(url) as db:
        tables = [
            name
            for (name,) in db.execute(
                "SELECT table_name FROM information_schema.tables"
                " WHERE table_schema = current_schema() ORDER BY table_name"
            )
        ]
        return {
            table: sorted(
                repr(row)
                for row in db.execute(
                    sql.SQL("SELECT * FROM {}").format(sql.Identifier(table))
                ).fetchall()
            )
            for table in tables
        }


def advisory_holders(url):
    with psycopg.connect(url) as db:
        return {
            pid
            for (pid,) in db.execute(
                "SELECT pid FROM pg_locks WHERE locktype = 'advisory' AND granted"
            )
        }


@pytest.mark.parametrize("tmp_stores", backends("#98")[1:], indirect=True)
async def test_DB8_a_stale_fence_never_writes_on_postgres(tmp_path, tmp_stores):
    url = tmp_stores.database
    lock = tmp_stores.lock  # the second execution's lock
    harness, entered, release = blocking_harness(tmp_path, url)
    before = advisory_holders(url)
    run = asyncio.create_task(harness.run("lead", "Send x", thread=THREAD))
    await asyncio.wait_for(entered.wait(), 30)
    holders = advisory_holders(url) - before
    assert holders, "the execution holds no advisory lock"
    with psycopg.connect(url, autocommit=True) as db:
        for pid in holders:  # the holder's lock connection drops; the holder runs on
            db.execute("SELECT pg_terminate_backend(%s)", (pid,))
    fence = lock.acquire(THREAD)  # a second execution takes the thread
    snapshot = rows(url)
    release.set()
    with pytest.raises(StaleFence):
        await asyncio.wait_for(run, 30)
    assert rows(url) == snapshot  # no store and no checkpoint changed
    lock.release(fence)


@pytest.mark.parametrize("tmp_stores", backends("#98", sqlite="#98")[:1], indirect=True)
async def test_DB8_a_held_fence_never_goes_stale_on_sqlite(tmp_path, tmp_stores):
    lock = tmp_stores.lock
    harness, entered, release = blocking_harness(tmp_path, None)
    harness_lock = type(lock)(harness.database)
    run = asyncio.create_task(harness.run("lead", "Send x", thread=THREAD))
    await asyncio.wait_for(entered.wait(), 30)
    with pytest.raises(ThreadBusy):  # the flock holds while its holder lives
        harness_lock.acquire(THREAD)
    release.set()
    status = await asyncio.wait_for(run, 30)
    assert not isinstance(status, Paused)
    assert status.result.status == "done"
    assert status.result.answer == "done"
