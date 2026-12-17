"""#175 (S1, ADR 0100): the outbox reads one thread's events, numbered, by run."""

import pytest

from contract.outbox import Outbox, StoredEvent, ThreadEvents, thread_prefix
from runtimes.wiring import Backend
from tests.support import backends, run_scope


def event(n):
    return {"type": "CUSTOM", "name": "n", "value": n}


@pytest.mark.parametrize("tmp_stores", backends(None), indirect=True)
def test_a_thread_reads_only_its_own_events_with_their_numbers_and_runs(tmp_stores):
    store = Backend(tmp_stores.database).outbox
    assert isinstance(store, ThreadEvents)
    outbox = Outbox(store)
    # A thread id that prefixes another's, and one with JSON's special characters.
    a1, a2 = run_scope(thread="t", run="r1"), run_scope(thread="t", run="r2")
    other = run_scope(thread="t2", run="r3")
    odd = run_scope(thread='t"%_\\', run="r4")
    for i, scope in enumerate([a1, other, a1, odd, a2]):
        outbox.emit(scope, f"k{i}", event(i))

    assert outbox.thread("t") == [
        StoredEvent(seq=1, run_id="r1", event=event(0)),
        StoredEvent(seq=3, run_id="r1", event=event(2)),
        StoredEvent(seq=5, run_id="r2", event=event(4)),
    ]
    assert outbox.thread("t", after=3) == [
        StoredEvent(seq=5, run_id="r2", event=event(4))
    ]
    assert [e.seq for e in outbox.thread('t"%_\\')] == [4]
    assert outbox.thread("t%") == []
    assert outbox.thread("nobody") == []


def test_the_prefix_is_the_start_of_every_stored_key_of_the_thread():
    assert thread_prefix("t") == '["t",'
    assert thread_prefix('a"b') == '["a\\"b",'
