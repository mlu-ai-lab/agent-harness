"""Thread reads use an exact, indexed range over encoded outbox keys."""

from contextlib import closing

import psycopg
import pytest

from contract import sqlite
from contract.outbox import Outbox
from ports.postgres import PostgresOutboxStore
from runtimes.wiring import Backend
from tests.support import backends, postgres_schema, run_scope


@pytest.mark.parametrize("tmp_stores", backends(None), indirect=True)
def test_thread_read_keeps_cursor_order_and_compares_encoded_ids_exactly(tmp_stores):
    backend = Backend(tmp_stores.database)
    outbox = Outbox(backend.outbox)
    thread = '雪"_%\\'
    backend.owners.claim(thread, tenant_id="acme", user_id="alice")
    for n, (current, run) in enumerate(
        [(thread, "a"), (thread + "x", "other"), (thread, "b"), (thread, "a")]
    ):
        outbox.emit(run_scope(thread=current, run=run), str(n), {"n": n})

    assert [(e.seq, e.run_id, e.event) for e in outbox.thread(thread, after=1)] == [
        (3, "b", {"n": 2}),
        (4, "a", {"n": 3}),
    ]
    assert len(outbox.thread(thread, tenant_id="acme")) == 3
    assert outbox.thread(thread, tenant_id="another") == []


def test_sqlite_thread_query_uses_key_range(tmp_path, monkeypatch):
    database = tmp_path / "harness.sqlite"
    store = sqlite.SQLiteOutboxStore(database)
    connect = sqlite.connect
    statements = []

    def traced(path):
        db = connect(path)
        db.set_trace_callback(statements.append)
        return db

    monkeypatch.setattr(sqlite, "connect", traced)
    store.thread("thread", after=99)
    query = next(sql for sql in statements if "FROM outbox" in sql)
    with closing(connect(database)) as db:
        plan = db.execute("EXPLAIN QUERY PLAN " + query).fetchall()
    assert any("(key>? AND key<?)" in row[3] for row in plan), plan


def test_postgres_migrates_bytewise_key_index():
    with postgres_schema() as url:
        PostgresOutboxStore(url)
        with psycopg.connect(url) as db:
            definition = db.execute(
                "SELECT indexdef FROM pg_indexes"
                " WHERE schemaname = current_schema() AND indexname = 'outbox_key_c'"
            ).fetchone()
        assert definition is not None
        assert '(key COLLATE "C")' in definition[0]
