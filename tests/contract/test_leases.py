"""DB11 (M2b, #53): the lease table and the worker (S7, ADR 0086).

Postgres only: SQLite runs in one process, so it has no lease store. Each test
gets a fresh schema through `tmp_stores` and reads time from `fake_clock`, so a
lease expires when the test moves the clock on, not after a wait. A lease's
token is its thread's fence token (C6): a takeover makes every write under the
old token raise `StaleFence`, as DB8 shows for a lost advisory lock.
"""

import asyncio
import threading

import pytest

from agents.harness import Harness
from agents.tools import tool
from contract.fence import Fence, StaleFence, fenced
from contract.recording import Recording
from kernel.brain import Pins
from kernel.effects import Decision
from kernel.ids import RunScope
from kernel.ports import Paused
from tests.contract.test_stores import rows
from tests.support import ScriptedModel, backends, final, response, stub_xfail

pytestmark = [
    pytest.mark.parametrize("tmp_stores", backends(None)[1:], indirect=True),
    stub_xfail("#53"),
]

TTL = 10.0


def leases(tmp_stores, clock):
    from ports.postgres import PostgresLeaseStore

    return PostgresLeaseStore(tmp_stores.database, clock=clock)


def scope(thread, run, *path):
    return RunScope(thread_id=thread, run_id=run, path=tuple(path))


def test_DB11_workers_claiming_at_once_never_take_the_same_run(tmp_stores, fake_clock):
    store = leases(tmp_stores, fake_clock)
    queued = {(f"thread-{i}", f"run-{i}") for i in range(6)}
    for thread, run in sorted(queued):
        store.enqueue(thread, run, code_version="v1")
    claimed, start = [], threading.Barrier(10)

    def worker(name):
        own = leases(tmp_stores, fake_clock)  # its own connections, as a process has
        start.wait()
        while (lease := own.claim(name, code_version="v1", ttl_s=TTL)) is not None:
            claimed.append(lease)

    threads = [threading.Thread(target=worker, args=(f"w{i}",)) for i in range(10)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    taken = [(lease.thread_id, lease.run_id) for lease in claimed]
    assert sorted(taken) == sorted(queued)  # each run once, none twice
    assert all(
        lease.expires_at == pytest.approx(fake_clock() + TTL) for lease in claimed
    )


def test_DB11_a_renewed_lease_is_not_taken(tmp_stores, fake_clock):
    store = leases(tmp_stores, fake_clock)
    store.enqueue("t", "r", code_version="v1")
    first = store.claim("w1", code_version="v1", ttl_s=TTL)
    assert first is not None and (first.thread_id, first.run_id) == ("t", "r")
    assert first.worker == "w1"
    fake_clock.advance(TTL - 2)
    renewed = store.renew(first, ttl_s=TTL)
    assert renewed.token == first.token
    assert renewed.expires_at == pytest.approx(fake_clock() + TTL)
    fake_clock.advance(TTL - 2)  # past the first expiry, inside the renewed one
    assert store.claim("w2", code_version="v1", ttl_s=TTL) is None


def test_DB11_an_expired_lease_is_taken_with_a_higher_fencing_number(
    tmp_stores, fake_clock
):
    store = leases(tmp_stores, fake_clock)
    store.enqueue("t", "r", code_version="v1")
    old = store.claim("w1", code_version="v1", ttl_s=TTL)
    assert store.claim("w2", code_version="v1", ttl_s=TTL) is None  # held
    fake_clock.advance(TTL + 1)
    new = store.claim("w2", code_version="v1", ttl_s=TTL)
    assert new is not None and old is not None
    assert (new.thread_id, new.run_id, new.worker) == ("t", "r", "w2")
    assert new.token > old.token
    stale = writes(tmp_stores)
    snapshot = rows(tmp_stores.database)
    with pytest.raises(StaleFence):
        store.renew(old, ttl_s=TTL)
    for write in stale:
        with fenced(Fence(thread_id="t", token=old.token)), pytest.raises(StaleFence):
            write()
    assert rows(tmp_stores.database) == snapshot  # the old holder changed nothing
    with fenced(Fence(thread_id="t", token=new.token)):
        for write in stale:
            write()  # the new holder writes
    assert store.renew(new, ttl_s=TTL).token == new.token


def writes(tmp_stores):
    """One write to each store, under thread "t", run "r"."""
    at = scope("t", "r", "tool:0.0")
    decision = Decision(approved=True, args_hash="a" * 64, approver="Mi")
    recording = Recording(
        thread_id="t",
        run_id="r",
        path=("llm:0",),
        attempt=1,
        kind="model",
        request_hash="r" * 64,
        result="x",
    )
    # Each store is opened (its tables made) now, before any snapshot is taken.
    ledger, approvals, pins = tmp_stores.ledger, tmp_stores.approvals, tmp_stores.pins
    attempts, events, recordings = (
        tmp_stores.attempts,
        tmp_stores.events,
        tmp_stores.recordings,
    )
    return [
        lambda: ledger.start("key-t-r"),
        lambda: approvals.put(at, decision),
        lambda: pins.put(at, Pins()),
        lambda: attempts.increment(at),
        lambda: events.append("event-t-r", {"type": "X"}),
        lambda: recordings.put(recording),
    ]


def test_DB11_a_worker_claims_only_runs_of_its_code_version(tmp_stores, fake_clock):
    store = leases(tmp_stores, fake_clock)
    store.enqueue("t1", "r1", code_version="v1")
    store.enqueue("t2", "r2", code_version="v2")
    got = store.claim("new", code_version="v2", ttl_s=TTL)
    assert got is not None and (got.thread_id, got.run_id) == ("t2", "r2")
    assert store.claim("new", code_version="v2", ttl_s=TTL) is None
    fake_clock.advance(TTL + 1)  # an expired v1 lease is no v2 worker's either
    old = store.claim("old", code_version="v1", ttl_s=TTL)
    assert old is not None and (old.thread_id, old.run_id) == ("t1", "r1")
    fake_clock.advance(TTL + 1)
    assert store.claim("new", code_version="v2", ttl_s=TTL) is not None  # its own
    assert store.claim("new", code_version="v2", ttl_s=TTL) is None


# ---- the worker -------------------------------------------------------------


class Seen:
    """The worker's host: keeps each status it returned and each error it raised."""

    def __init__(self, inner):
        self.inner, self.statuses, self.raised = inner, [], []

    def __getattr__(self, name):
        return getattr(self.inner, name)

    async def _seen(self, call):
        try:
            status = await call
        except Exception as error:
            self.raised.append(error)
            raise
        self.statuses.append(status)
        return status

    async def start(self, thread_id, agent, task, **options):
        return await self._seen(self.inner.start(thread_id, agent, task, **options))

    async def resume(self, thread_id, answers, **options):
        return await self._seen(self.inner.resume(thread_id, answers, **options))


async def until(found, what, timeout=30.0):
    deadline = asyncio.get_running_loop().time() + timeout
    while (value := found()) is None:
        if asyncio.get_running_loop().time() > deadline:
            raise TimeoutError(f"waited {timeout}s for {what}")
        await asyncio.sleep(0.05)
    return value


def gated_harness(tmp_path, url):
    @tool(risk="write", approval=True)
    def publish(text: str) -> str:
        """Publish a text."""
        return "published"

    (tmp_path / "agents").mkdir()
    (tmp_path / "agents" / "gated.md").write_text(
        "---\ndescription: Publishes\ntools: [publish]\n---\nPublish.\n"
    )
    model = ScriptedModel(
        {
            ("llm:0",): response(calls=[("call_0", "publish", {"text": "news"})]),
            ("llm:1",): final("published"),
        }
    )
    return Harness.from_dir(
        tmp_path / "agents",
        model=model,
        tools=[publish],
        runtime="langgraph",
        home=tmp_path / "home",
        database=url,
    )


async def test_DB11_a_paused_run_holds_no_lease_and_an_answer_queues_it_again(
    tmp_path, tmp_stores, fake_clock
):
    from server.worker import Worker, answer, submit

    store = leases(tmp_stores, fake_clock)
    host = Seen(gated_harness(tmp_path, tmp_stores.database).host)
    worker = Worker(host, store, code_version="v1", ttl_s=TTL, renew_s=0.1)
    serving = asyncio.create_task(worker.serve())
    try:
        run_id = await submit(host, store, "t", "gated", "Publish", code_version="v1")
        paused = await until(
            lambda: next((s for s in host.statuses if isinstance(s, Paused)), None),
            "the run's pause",
        )
        assert paused.run_id == run_id
        fake_clock.advance(TTL * 6)  # a lease still held would have expired
        assert store.claim("probe", code_version="v1", ttl_s=TTL) is None
        [request] = paused.requests
        decision = Decision(approved=True, args_hash=request.args_hash, approver="Mi")
        await answer(host, store, "t", {request.approval_id: decision})
        done = await until(
            lambda: next((s for s in host.statuses if not isinstance(s, Paused)), None),
            "the answered run's end",
        )
        assert (done.run_id, done.result.status) == (run_id, "done")
        assert done.result.answer == "published"
        assert not host.raised
    finally:
        serving.cancel()
        await asyncio.gather(serving, return_exceptions=True)


async def test_DB11_after_a_takeover_the_old_workers_writes_raise_stale_fence(
    tmp_path, tmp_stores, fake_clock
):
    from server.worker import Worker, submit
    from tests.contract.test_stores import blocking_harness

    url = tmp_stores.database
    store = leases(tmp_stores, fake_clock)
    harness, entered, release = blocking_harness(tmp_path, url)
    host = Seen(harness.host)
    # It never renews in this test: it stands for a holder that stalled.
    worker = Worker(host, store, code_version="v1", ttl_s=TTL, renew_s=3600)
    serving = asyncio.create_task(worker.serve())
    try:
        await submit(host, store, "t", "lead", "Send x", code_version="v1")
        await asyncio.wait_for(entered.wait(), 30)  # inside its write tool's step
        fake_clock.advance(TTL + 1)
        taken = store.claim("w2", code_version="v1", ttl_s=TTL)
        assert taken is not None and taken.thread_id == "t"
        snapshot = rows(url)
        release.set()
        await until(
            lambda: next((e for e in host.raised if isinstance(e, StaleFence)), None),
            "the old holder's StaleFence",
        )
        await asyncio.sleep(0.5)  # anything else it would write, renew or release
        assert rows(url) == snapshot  # no store, checkpoint or lease row changed
        assert not host.statuses
    finally:
        serving.cancel()
        await asyncio.gather(serving, return_exceptions=True)
