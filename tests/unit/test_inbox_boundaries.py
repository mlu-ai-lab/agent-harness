import pytest

from contract.fence import StaleFence, fenced
from runtimes.wiring import Backend
from tests.support import backends, run_scope


@pytest.mark.parametrize("tmp_stores", backends(None), indirect=True)
def test_an_empty_inbox_boundary_stays_empty_on_retry(tmp_stores):
    backend = Backend(tmp_stores.database)
    inbox, lock = backend.inbox, backend.threads
    first = run_scope("inbox:0", thread="t", run="r")
    second = run_scope("inbox:1", thread="t", run="r")
    kinds = frozenset({"steer"})
    fence = lock.acquire("t")
    try:
        with fenced(fence):
            assert inbox.take(first, kinds) == []
    finally:
        lock.release(fence)

    seq = inbox.put("t", "r", "steer", "Arrived after the empty read")
    fence = lock.acquire("t")
    try:
        with fenced(fence):
            assert inbox.take(first, kinds) == []
            [entry] = inbox.take(second, kinds)
            assert entry.seq == seq
    finally:
        lock.release(fence)


@pytest.mark.parametrize("tmp_stores", backends(None), indirect=True)
def test_another_threads_fence_cannot_consume_the_inbox(tmp_stores):
    backend = Backend(tmp_stores.database)
    inbox, lock = backend.inbox, backend.threads
    scope = run_scope("inbox:0", thread="target", run="r")
    kinds = frozenset({"steer"})
    seq = inbox.put("target", "r", "steer", "For the target thread")
    fence = lock.acquire("other")
    try:
        with fenced(fence), pytest.raises(StaleFence):
            inbox.take(scope, kinds)
    finally:
        lock.release(fence)

    fence = lock.acquire("target")
    try:
        with fenced(fence):
            [entry] = inbox.take(scope, kinds)
            assert entry.seq == seq
    finally:
        lock.release(fence)
