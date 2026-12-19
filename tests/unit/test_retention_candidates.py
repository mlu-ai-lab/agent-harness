"""Indexed retention candidates still need the run's real last event."""

import pytest

from contract.outbox import Outbox
from contract.retention import DAY_S, due
from runtimes.wiring import Backend
from tests.support import backends, run_scope


@pytest.mark.parametrize("tmp_stores", backends(None), indirect=True)
def test_retention_cutoff_preserves_last_event_and_latest_run(tmp_stores, monkeypatch):
    stores = Backend(tmp_stores.database)
    outbox = Outbox(stores.outbox)
    stores.owners.claim("short", tenant_id="acme", user_id="a")
    stores.owners.claim("long", tenant_id="globex", user_id="b")
    now = 50 * DAY_S

    def emit(thread, run, key, at, event):
        monkeypatch.setattr("time.time", lambda: at)
        outbox.emit(run_scope(thread=thread, run=run), key, event)

    finished = {"type": "RUN_FINISHED", "result": {"status": "done"}}
    started = {"type": "RUN_STARTED"}
    emit("short", "old", "finish", now - 5 * DAY_S, finished)
    emit("long", "old", "finish", now - 5 * DAY_S, finished)
    emit("short", "resumed", "finish", now - 5 * DAY_S, finished)
    # Later sequence with an earlier wall-clock time still wins.
    emit("short", "resumed", "resume", now - 6 * DAY_S, started)
    emit("short", "later", "start", now - DAY_S, started)
    emit("default", "old", "finish", now - 31 * DAY_S, finished)

    windows = {"acme": 5, "globex": 10}
    eligible = due(stores, now=now, windows=windows)
    assert [(r.thread_id, r.run_id, r.latest) for r in eligible] == [
        ("short", "old", False),
        ("default", "old", True),
    ]

    # The nightly path must supply an age threshold to the indexed store read.
    def full_scan(*args, **kwargs):
        raise AssertionError("nightly retention read all run ends")

    monkeypatch.setattr(type(stores.retention), "ended", full_scan)
    assert due(stores, now=now, windows=windows) == eligible


def test_sqlite_retention_candidate_read_uses_partial_age_index(tmp_path, monkeypatch):
    from contextlib import closing

    from contract import sqlite

    path = tmp_path / "retention.sqlite"
    stores = Backend(path)
    connect = sqlite.connect
    queries = []

    def traced(path):
        db = connect(path)
        db.set_trace_callback(queries.append)
        return db

    monkeypatch.setattr(sqlite, "connect", traced)
    assert due(stores, now=50 * DAY_S, windows={}) == []
    query = next(
        query for query in queries if "instr(event," in query and "SELECT" in query
    )
    with closing(connect(path)) as db:
        plan = list(db.execute("EXPLAIN QUERY PLAN " + query))
    assert any("outbox_retention_at (at<?)" in row[3] for row in plan), plan
