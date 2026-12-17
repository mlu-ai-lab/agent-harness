"""Edges of the Postgres stores DB1–DB6 leave open, run on both backends."""

import sqlite3
import threading

import psycopg
import pytest

from contract.recording import RecordedDecision, RecordedRun, Recording
from kernel.context import CredentialsHandle, RunContext
from kernel.ids import RunScope
from tests.support import backends

BOTH = backends(None)


@pytest.mark.parametrize("tmp_stores", BOTH, indirect=True)
def test_stores_opened_at_once_on_a_new_database_all_open(tmp_stores):
    errors: list[BaseException] = []

    def open_all():
        try:
            for name in (
                "ledger",
                "approvals",
                "pins",
                "attempts",
                "events",
                "recordings",
            ):
                getattr(tmp_stores, name)
        except BaseException as error:
            errors.append(error)

    threads = [threading.Thread(target=open_all) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    assert (
        tmp_stores.attempts.increment(RunScope(thread_id="t", run_id="r", path=())) == 1
    )


@pytest.mark.parametrize("tmp_stores", BOTH, indirect=True)
def test_a_run_lists_its_recordings_in_byte_order(tmp_stores):
    paths = [("agent:0.0", "llm:0"), ("Agent:0.0", "llm:0"), ("a b",), ("a-b",)]
    for path in paths:
        tmp_stores.recordings.put(
            Recording(
                thread_id="t",
                run_id="r",
                path=path,
                attempt=1,
                kind="model",
                request_hash="r" * 64,
                result=None,
            )
        )
    listed = [r.path for r in tmp_stores.recordings.run("r")]
    assert listed == [
        ("Agent:0.0", "llm:0"),
        ("a b",),
        ("a-b",),
        ("agent:0.0", "llm:0"),
    ]


@pytest.mark.parametrize("tmp_stores", BOTH, indirect=True)
def test_a_run_keeps_its_cap_exactly(tmp_stores):
    run = RecordedRun(
        thread_id="t", run_id="r", agent="a", task="go", max_cost_usd=0.123456789
    )
    tmp_stores.recordings.begin(run)
    assert tmp_stores.recordings.started("r") == run


CONTEXT = RunContext(
    user_id="u42",
    tenant_id="acme",
    budget_usd=0.5,
    credentials=CredentialsHandle(ref="user:42"),
)


@pytest.mark.parametrize("tmp_stores", BOTH, indirect=True)
def test_a_run_keeps_whole_context(tmp_stores):
    """Who a run acted for, with the handle but never a secret (#109)."""
    run = RecordedRun(
        thread_id="t",
        run_id="r",
        agent="a",
        task="go",
        max_cost_usd=2.0,
        context=CONTEXT,
    )
    tmp_stores.recordings.begin(run)
    assert tmp_stores.recordings.started("r") == run
    assert tmp_stores.recordings.started("r").context == CONTEXT


@pytest.mark.parametrize("tmp_stores", BOTH, indirect=True)
def test_a_stale_ask_keeps_why_it_went_stale(tmp_stores):
    """The result the ask step gave, so a replay gives the brain the same (#105)."""
    expired = RecordedDecision(
        thread_id="t",
        run_id="r",
        path=("ask:0.0",),
        approval_id="ask:0.0",
        args_hash="h",
        decision=None,
        stale="Stale: the approval request expired",
    )
    tmp_stores.recordings.decide(expired)
    [kept] = tmp_stores.recordings.decisions("r")
    assert (kept, kept.stale) == (expired, "Stale: the approval request expired")


# The recorded run and ask tables as they were before #105 and #109.
_OLD_TABLES = {
    "sqlite": (
        "CREATE TABLE recorded_runs (run_id TEXT PRIMARY KEY,"
        " thread_id TEXT NOT NULL, agent TEXT NOT NULL, task TEXT NOT NULL,"
        " max_cost_usd REAL)",
        "CREATE TABLE recorded_asks (thread_id TEXT NOT NULL,"
        " run_id TEXT NOT NULL, path TEXT NOT NULL, approval_id TEXT NOT NULL,"
        " args_hash TEXT NOT NULL, decision TEXT,"
        " PRIMARY KEY (thread_id, run_id, path, approval_id))",
        "INSERT INTO recorded_runs VALUES ('old', 't', 'a', 'go', 0.25)",
        "INSERT INTO recorded_asks VALUES ('t', 'old', '[\"tool:1.0\"]',"
        " 'tool:1.0/ask:0', 'h', NULL)",
    ),
    "postgres": (
        "CREATE TABLE recorded_runs (run_id TEXT PRIMARY KEY,"
        " thread_id TEXT NOT NULL, agent TEXT NOT NULL, task TEXT NOT NULL,"
        " max_cost_usd DOUBLE PRECISION)",
        "CREATE TABLE recorded_asks"
        " (seq BIGINT GENERATED ALWAYS AS IDENTITY, thread_id TEXT NOT NULL,"
        " run_id TEXT NOT NULL, path TEXT NOT NULL, approval_id TEXT NOT NULL,"
        " args_hash TEXT NOT NULL, decision TEXT,"
        " PRIMARY KEY (thread_id, run_id, path, approval_id))",
        "INSERT INTO recorded_runs VALUES ('old', 't', 'a', 'go', 0.25)",
        "INSERT INTO recorded_asks"
        " (thread_id, run_id, path, approval_id, args_hash, decision)"
        " VALUES ('t', 'old', '[\"tool:1.0\"]', 'tool:1.0/ask:0', 'h', NULL)",
    ),
}


def _execute(tmp_stores, statements):
    if tmp_stores.backend == "sqlite":
        with sqlite3.connect(tmp_stores.database) as db:
            for statement in statements:
                db.execute(statement)
    else:
        with psycopg.connect(tmp_stores.database, autocommit=True) as db:
            for statement in statements:
                db.execute(statement)


@pytest.mark.parametrize("tmp_stores", BOTH, indirect=True)
def test_recordings_made_before_contexts_and_stale_reasons_still_read(tmp_stores):
    """A database from before #105 and #109 opens, reads and records."""
    _execute(tmp_stores, _OLD_TABLES[tmp_stores.backend])
    store = tmp_stores.recordings
    assert store.started("old") == RecordedRun(
        thread_id="t", run_id="old", agent="a", task="go", max_cost_usd=0.25
    )
    [stale] = store.decisions("old")
    assert (stale.decision, stale.stale) == (None, None)
    test_a_run_keeps_whole_context(tmp_stores)
    test_a_stale_ask_keeps_why_it_went_stale(tmp_stores)
