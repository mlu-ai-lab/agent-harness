"""C6 edges DB8 leaves open (#98), on both backends: every store write and every
checkpoint save checks the fence in force, in the write's own transaction."""

import asyncio
import sqlite3
import threading
import time
from contextlib import closing, contextmanager
from types import SimpleNamespace

import psycopg
import pytest
from langgraph.checkpoint.base import empty_checkpoint
from psycopg import sql

from agents.harness import Harness
from agents.tools import tool
from contract.fence import Fence, StaleFence, fenced
from contract.recording import RecordedDecision, RecordedRun, Recording
from contract.version import VersionStamp
from kernel.brain import Pins, SkillPin
from kernel.effects import Decision, EffectResult
from runtimes.langgraph import _checkpoints, _saver
from tests.support import (
    ScriptedModel,
    backends,
    final,
    response,
    run_scope,
    stores,
)

BOTH = backends(None)
THREAD, RUN = "thread-1", "run-1"


def writes(tmp_stores):
    """One call of every store write, by name; every store opens now, so the
    calls create no table."""
    names = "ledger approvals pins attempts events recordings stamps segments answers"
    stores = SimpleNamespace(
        **{name: getattr(tmp_stores, name) for name in names.split()}
    )
    s = run_scope("tool:0.0", thread=THREAD, run=RUN)
    decision = Decision(args_hash="h", approved=True, approver="mi")
    stamp = VersionStamp(
        agent="lead",
        prompt_hash="p",
        model="m",
        tool_schemas={},
        skills={},
        state_version=1,
    )
    return {
        "ledger.record": lambda: stores.ledger.record("new", s, "send"),
        "ledger.start": lambda: stores.ledger.start("new"),
        "ledger.finish": lambda: stores.ledger.finish(
            "started", EffectResult(effect_id="tool:0.0", value=1)
        ),
        "ledger.clear": lambda: stores.ledger.clear("started"),
        "approvals.put": lambda: stores.approvals.put(s, decision),
        "pins.put": lambda: stores.pins.put(
            s,
            Pins(
                skills={
                    "a": SkillPin(
                        name="a", description="d", version="1", trusted=True, files={}
                    )
                }
            ),
        ),
        "attempts.increment": lambda: stores.attempts.increment(s),
        "events.append": lambda: stores.events.append("key", {"type": "X"}),
        "recordings.put": lambda: stores.recordings.put(
            Recording(
                thread_id=THREAD,
                run_id=RUN,
                path=("tool:0.0",),
                attempt=1,
                kind="tool",
                request_hash="h",
                result=1,
            )
        ),
        "recordings.begin": lambda: stores.recordings.begin(
            RecordedRun(thread_id=THREAD, run_id=RUN, agent="lead", task="t")
        ),
        "recordings.decide": lambda: stores.recordings.decide(
            RecordedDecision(
                thread_id=THREAD,
                run_id=RUN,
                path=("ask:0",),
                approval_id="ask:0",
                args_hash="h",
                decision=decision,
            )
        ),
        "stamps.begin": lambda: stores.stamps.begin(THREAD, "run-2"),
        "stamps.paused": lambda: stores.stamps.paused(THREAD, [("ask:0",)]),
        "stamps.put": lambda: stores.stamps.put(
            run_scope(thread=THREAD, run=RUN), 0, stamp
        ),
        "segments.first": lambda: stores.segments.first(THREAD),
        "segments.next": lambda: stores.segments.next(THREAD),
        "answers.deliver": lambda: stores.answers.deliver(
            THREAD, {"ask:0": "i0"}, {"ask:0": decision}, 1.0
        ),
    }


def rows(stores):
    """Every row of every table in the stores' database, checkpoints included."""
    if stores.backend == "sqlite":
        with sqlite3.connect(stores.database) as db:
            names = [
                name
                for (name,) in db.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                )
            ]
            return {
                name: sorted(map(repr, db.execute(f'SELECT * FROM "{name}"')))
                for name in names
            }
    with psycopg.connect(stores.database) as db:
        names = [
            name
            for (name,) in db.execute(
                "SELECT table_name FROM information_schema.tables"
                " WHERE table_schema = current_schema()"
            )
        ]
        return {
            name: sorted(
                map(
                    repr,
                    db.execute(
                        sql.SQL("SELECT * FROM {}").format(sql.Identifier(name))
                    ),
                )
            )
            for name in names
        }


@pytest.mark.parametrize("tmp_stores", BOTH, indirect=True)
def test_every_store_write_under_a_stale_fence_raises_and_changes_nothing(
    tmp_stores,
):
    lock = tmp_stores.lock
    stale = lock.acquire(THREAD)
    lock.release(stale)
    current = lock.acquire(THREAD)
    calls = writes(tmp_stores)
    tmp_stores.ledger.start("started")  # no fence in force: written as before
    tmp_stores.stamps.begin(THREAD, RUN)
    before = rows(tmp_stores)
    for name, write in calls.items():
        with fenced(stale), pytest.raises(StaleFence):
            write()
        assert rows(tmp_stores) == before, name
    with fenced(current):
        for write in calls.values():
            write()
    assert tmp_stores.ledger.get("new").status == "started"
    assert (
        tmp_stores.attempts.increment(run_scope("tool:0.0", thread=THREAD, run=RUN))
        == 2
    )
    lock.release(current)


@pytest.mark.parametrize("tmp_stores", BOTH, indirect=True)
def test_a_fence_this_database_never_issued_is_stale(tmp_stores):
    with fenced(Fence(thread_id=THREAD, token=1)), pytest.raises(StaleFence):
        tmp_stores.attempts.increment(run_scope(thread=THREAD, run=RUN))


@contextmanager
def outbox_held(stores):
    """Another connection holds the outbox's write lock until the block ends."""
    if stores.backend == "sqlite":
        db = sqlite3.connect(stores.database, isolation_level=None)
        db.execute("BEGIN IMMEDIATE")
    else:
        db = psycopg.connect(stores.database)
        db.execute("LOCK TABLE outbox IN EXCLUSIVE MODE")
    try:
        yield
    finally:
        db.commit()
        db.close()


@pytest.mark.parametrize("tmp_stores", BOTH, indirect=True)
def test_a_write_that_checked_its_fence_commits_before_the_next_acquire(tmp_stores):
    # A write waits for the outbox's lock after it may have checked its fence;
    # meanwhile the lock is lost and the thread taken again. The write lands
    # only if it commits before the new holder's acquire returns.
    lock, outbox = tmp_stores.lock, tmp_stores.events
    stale = lock.acquire(THREAD)
    landed, seen = [], []

    def write():
        with fenced(stale):
            try:
                outbox.append("stale", {"type": "stale"})
                landed.append(True)
            except StaleFence:
                landed.append(False)

    def take():
        current = lock.acquire(THREAD)
        seen.append([event["type"] for event in outbox.read()] == ["stale"])
        lock.release(current)

    with outbox_held(tmp_stores):
        writer = threading.Thread(target=write)
        writer.start()
        time.sleep(0.3)  # the write is waiting for the outbox
        lock.release(stale)  # the lock is lost while its holder writes on
        taker = threading.Thread(target=take)
        taker.start()
        time.sleep(0.3)
    writer.join(30)
    taker.join(30)
    assert landed == seen


def blocking_harness(home, database):
    """A LangGraph harness whose write tool waits for the test inside its step."""
    entered, release = asyncio.Event(), asyncio.Event()

    @tool(risk="write")
    async def send(value: str) -> str:
        """Send a value."""
        entered.set()
        await release.wait()
        return "sent " + value

    lead = home / "lead.md"
    home.mkdir(parents=True, exist_ok=True)
    lead.write_text("---\ndescription: Sends\ntools: [send]\n---\nSend x.\n")
    model = ScriptedModel(
        {
            ("llm:0",): response(calls=[("call_0", "send", {"value": "x"})]),
            ("llm:1",): final("done"),
        }
    )
    harness = Harness(
        [lead],
        model=model,
        tools=[send],
        runtime="langgraph",
        home=home,
        database=database,
    )
    return harness, entered, release


@pytest.mark.parametrize("tmp_stores", BOTH, indirect=True)
async def test_a_run_that_lost_its_lock_saves_no_step_and_no_checkpoint(
    tmp_path, tmp_stores
):
    postgres = tmp_stores.backend == "postgres"
    harness, entered, release = blocking_harness(
        tmp_path / "home", tmp_stores.database if postgres else None
    )
    if not postgres:
        tmp_stores = type(tmp_stores)(database=harness.database)
    run = asyncio.create_task(harness.run("lead", "Send x", thread=THREAD))
    await asyncio.wait_for(entered.wait(), 30)
    # The run's lock drops while it runs on (a lost Postgres session, a lease
    # that ran out), and a second execution takes the thread.
    harness.host.backend.threads.release(Fence(thread_id=THREAD, token=1))
    lock = tmp_stores.lock
    current = lock.acquire(THREAD)
    assert current.token == 2
    before = rows(tmp_stores)
    release.set()
    with pytest.raises(StaleFence):
        await asyncio.wait_for(run, 30)
    assert rows(tmp_stores) == before
    lock.release(current)
    # The thread's next execution resumes the run the stale holder left.
    status = await harness.resume(THREAD, {})
    assert status.result.answer == "done"


@pytest.mark.parametrize("tmp_stores", backends(None)[1:], indirect=True)
def test_releasing_a_fence_whose_connection_the_server_dropped_is_quiet(tmp_stores):
    lock = tmp_stores.lock
    fence = lock.acquire(THREAD)
    (db, _key) = lock.held[(THREAD, fence.token)]
    with psycopg.connect(tmp_stores.database, autocommit=True) as admin:
        admin.execute("SELECT pg_terminate_backend(%s)", (db.info.backend_pid,))
    lock.release(fence)
    again = lock.acquire(THREAD)
    assert again.token == fence.token + 1
    lock.release(again)


@pytest.mark.parametrize("tmp_stores", BOTH, indirect=True)
def test_a_stale_holder_cannot_read_the_ledger_to_decide_a_send(tmp_stores):
    # Reading the new holder's claim, a stale holder of an idempotent tool
    # would send again; the new holder could then clear its claim and tell
    # the brain `retryable` (formal-verify, ledger-lock-lost).
    lock, ledger = tmp_stores.lock, tmp_stores.ledger
    stale = lock.acquire(THREAD)
    lock.release(stale)
    current = lock.acquire(THREAD)
    with fenced(current):
        ledger.start("k")
        assert ledger.get("k").status == "started"
    with fenced(stale), pytest.raises(StaleFence):
        ledger.get("k")
    assert ledger.get("k").status == "started"  # no fence in force: read as before
    lock.release(current)


@pytest.mark.parametrize("tmp_stores", BOTH, indirect=True)
async def test_every_checkpoint_save_under_a_stale_fence_raises_and_changes_nothing(
    tmp_stores,
):
    # The saver on its own, as LangGraphHost opens it: a checkpoint (with a
    # blob on Postgres), a task's writes and a thread delete each check the fence.
    lock = tmp_stores.lock
    stale = lock.acquire(THREAD)
    lock.release(stale)
    current = lock.acquire(THREAD)
    config = {"configurable": {"thread_id": THREAD, "checkpoint_ns": ""}}
    checkpoint = empty_checkpoint()
    checkpoint["channel_values"]["value"] = {"kept": "as a blob"}
    _checkpoints(tmp_stores.database)
    with _saver(tmp_stores.database) as saver:
        with fenced(current):
            saved = await saver.aput(config, checkpoint, {}, {"value": 1})
            await saver.aput_writes(saved, [("value", "current")], "task-1")
        before = rows(tmp_stores)
        with fenced(stale):
            with pytest.raises(StaleFence):
                await saver.aput(config, empty_checkpoint(), {}, {})
            with pytest.raises(StaleFence):
                await saver.aput_writes(saved, [("value", "stale")], "task-2")
            with pytest.raises(StaleFence):
                await saver.adelete_thread(THREAD)
        assert rows(tmp_stores) == before
    lock.release(current)


def test_an_unfenced_ledger_read_takes_no_write_lock(tmp_path):
    # PlainHost reads the ledger with no fence in force; another writer holding
    # SQLite's write lock must not make it wait.
    ledger = stores(tmp_path).ledger
    ledger.start("k")
    with closing(sqlite3.connect(ledger.path, isolation_level=None)) as other:
        other.execute("BEGIN IMMEDIATE")
        began = time.monotonic()
        assert ledger.get("k").status == "started"
        assert time.monotonic() - began < 1
        other.execute("ROLLBACK")
