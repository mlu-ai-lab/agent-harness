"""Ticket #9 (C5): the outbox owns keys, sequence numbers and exactly-once storage."""

import multiprocessing
import sqlite3
from pathlib import Path

from contract.outbox import Outbox, outbox_key
from contract.sqlite import SQLiteOutboxStore
from kernel.ids import RunScope


def scope(thread="t", run="r", path=()):
    return RunScope(thread_id=thread, run_id=run, path=path)


def event(n):
    return {"type": "CUSTOM", "name": "n", "value": n}


def test_append_numbers_events_from_one_with_no_gaps(tmp_path):
    store = SQLiteOutboxStore(tmp_path / "harness.sqlite")
    assert [store.append(k, event(i)) for i, k in enumerate("abc")] == [1, 2, 3]
    assert store.read() == [event(0), event(1), event(2)]


def test_a_second_append_of_a_key_changes_nothing_and_leaves_no_gap(tmp_path):
    store = SQLiteOutboxStore(tmp_path / "harness.sqlite")
    assert store.append("a", event(1)) == 1
    # Same key, other content (a re-run step): the first write stays authoritative.
    assert store.append("a", event(99)) == 1
    assert store.append("b", event(2)) == 2  # the duplicate consumed no number
    assert store.read() == [event(1), event(2)]


def test_read_after_returns_exactly_the_later_events_in_order(tmp_path):
    store = SQLiteOutboxStore(tmp_path / "harness.sqlite")
    for i in range(5):
        store.append(str(i), event(i))
    assert store.read(after=3) == [event(3), event(4)]  # numbers start at 1
    assert store.read(after=5) == []
    # A tailing reader's cursor is the count it has read: it never misses or repeats.
    seen, cursor = [], 0
    for i in range(5, 8):
        batch = store.read(cursor)
        seen += batch
        cursor += len(batch)
        store.append(str(i), event(i))
    seen += store.read(cursor)
    assert seen == [event(i) for i in range(8)]


def test_the_store_survives_reopening_and_is_shared_by_one_file(tmp_path):
    db = tmp_path / "harness.sqlite"
    SQLiteOutboxStore(db).append("a", event(1))
    assert SQLiteOutboxStore(db).append("a", event(2)) == 1
    assert SQLiteOutboxStore(db).append("b", event(2)) == 2
    with sqlite3.connect(db) as raw:
        assert raw.execute("PRAGMA journal_mode").fetchone()[0] == "wal"


def test_outbox_keys_include_thread_and_run_and_are_unambiguous():
    assert outbox_key(scope(), "k") == '["t","r","k"]'
    # Thread, run and key can't bleed into each other.
    assert outbox_key(scope("a/b", "c"), "d") != outbox_key(scope("a", "b/c"), "d")
    # The emitting step's path is not part of the key: the key names the event.
    assert outbox_key(scope(path=("llm:0",)), "k") == outbox_key(scope(), "k")


def test_two_runs_on_one_thread_never_dedupe_each_other(tmp_path):
    outbox = Outbox(SQLiteOutboxStore(tmp_path / "harness.sqlite"))
    for run in ("r1", "r2", "r1"):
        outbox.emit(scope(run=run), "same local key", event(run))
    outbox.emit(scope(thread="other", run="r1"), "same local key", event("other"))
    assert outbox.read() == [event("r1"), event("r2"), event("other")]
    assert outbox.read(after=1) == [event("r2"), event("other")]


def _append_many(path, worker, report):
    store = SQLiteOutboxStore(Path(path))
    keys = [str(n % 20) for n in range(worker, 60, 3)]
    report.put([(key, store.append(key, event(key))) for key in keys])


def test_concurrent_writers_share_one_dense_sequence(tmp_path):
    db = tmp_path / "harness.sqlite"
    SQLiteOutboxStore(db)
    ctx = multiprocessing.get_context("spawn")
    report = ctx.Queue()
    workers = [ctx.Process(target=_append_many, args=(db, n, report)) for n in range(3)]
    for worker in workers:
        worker.start()
    pairs = {pair for _ in workers for pair in report.get(timeout=60)}
    for worker in workers:
        worker.join(timeout=60)
    # 20 distinct keys, 60 appends: one number per key, numbers 1..20.
    assert len(pairs) == 20 and len({key for key, _ in pairs}) == 20
    assert sorted(seq for _, seq in pairs) == list(range(1, 21))
    assert len(SQLiteOutboxStore(db).read()) == 20
