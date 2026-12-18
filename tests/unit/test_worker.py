"""Edges of the worker and of a host running under a lease (S7, #53, ADR 0106)
that DB11 and X7 leave open. Postgres only, on a fresh schema."""

import asyncio

import psycopg
import pytest

from agents.harness import Harness
from contract.leases import leased
from contract.migrations import advisory_key
from kernel.effects import Decision
from kernel.ports import Finished
from ports.postgres import PostgresLeaseStore
from server.worker import Worker, answer, submit
from tests.contract.test_stores import blocking_harness, rows
from tests.support import ScriptedModel, backends, final

pytestmark = pytest.mark.parametrize("tmp_stores", backends(None)[1:], indirect=True)

TTL = 10.0


def greeter(tmp_path, url, model=None):
    (tmp_path / "agents").mkdir()
    (tmp_path / "agents" / "greeter.md").write_text(
        "---\ndescription: Greets\n---\nSay hi.\n"
    )
    return Harness.from_dir(
        tmp_path / "agents",
        model=model or ScriptedModel({("llm:0",): final("hi")}),
        runtime="langgraph",
        home=tmp_path / "home",
        database=url,
    ).host


def thread_lock_free(url, thread_id):
    """Whether this schema's advisory lock on the thread is free (taken and
    given back at once)."""
    with psycopg.connect(url, autocommit=True) as db:
        row = db.execute("SELECT current_schema()").fetchone()
        assert row is not None
        key = advisory_key(row[0], "thread", thread_id)
        got = db.execute("SELECT pg_try_advisory_lock(%s)", (key,)).fetchone()
        assert got is not None
        if got[0]:
            db.execute("SELECT pg_advisory_unlock(%s)", (key,))
        return got[0]


async def run_leased(host, store, worker="w"):
    lease = store.claim(worker, code_version="v1", ttl_s=TTL)
    assert lease is not None
    with leased(lease):
        return lease, await host.resume(lease.thread_id, {})


async def test_a_leased_run_keeps_its_queued_run_id_and_takes_no_thread_lock(
    tmp_path, tmp_stores, fake_clock
):
    url = tmp_stores.database
    store = PostgresLeaseStore(url, clock=fake_clock)
    harness, entered, release = blocking_harness(tmp_path, url)
    serving = asyncio.create_task(
        Worker(harness.host, store, code_version="v1", renew_s=0.1).serve()
    )
    try:
        run_id = await submit(
            harness.host, store, "t", "lead", "Send x", code_version="v1"
        )
        await asyncio.wait_for(entered.wait(), 30)
        assert thread_lock_free(url, "t")  # the lease is its hold on the thread
        release.set()
        for _ in range(600):
            events = harness.outbox.thread("t")
            if any(e.event["type"] == "RUN_FINISHED" for e in events):
                break
            await asyncio.sleep(0.05)
        assert {e.run_id for e in events} == {run_id}
        await asyncio.sleep(0.5)  # its release
    finally:
        release.set()  # a failed check must not leave the run waiting
        serving.cancel()
        await asyncio.gather(serving, return_exceptions=True)
    fake_clock.advance(TTL * 6)
    assert store.claim("probe", code_version="v1", ttl_s=TTL) is None  # released


async def test_a_run_taken_over_after_it_finished_is_not_run_again(
    tmp_path, tmp_stores, fake_clock
):
    url = tmp_stores.database
    store = PostgresLeaseStore(url, clock=fake_clock)
    model = ScriptedModel({("llm:0",): final("hi")})
    host = greeter(tmp_path, url, model)
    run_id = await submit(host, store, "t", "greeter", "Hi", code_version="v1")
    _, status = await run_leased(host, store, "w1")
    assert isinstance(status, Finished) and status.run_id == run_id
    # w1 died before its release: the lease expires and w2 takes the run over.
    fake_clock.advance(TTL + 1)
    with pytest.raises(RuntimeError, match="no run to resume"):
        await run_leased(host, store, "w2")
    assert len(model.requests) == 1  # nothing ran again


async def test_a_queued_run_starts_after_the_threads_last_run_finished(
    tmp_path, tmp_stores, fake_clock
):
    url = tmp_stores.database
    store = PostgresLeaseStore(url, clock=fake_clock)
    host = greeter(tmp_path, url)
    first = await host.start("t", "greeter", "Hi")  # a direct start, before workers
    run_id = await submit(host, store, "t", "greeter", "Hi again", code_version="v1")
    _, status = await run_leased(host, store)
    assert isinstance(status, Finished) and status.run_id == run_id != first.run_id


async def test_a_queued_start_on_a_thread_with_a_paused_run_is_refused(
    tmp_path, tmp_stores, fake_clock
):
    from tests.contract.test_leases import gated_harness

    url = tmp_stores.database
    store = PostgresLeaseStore(url, clock=fake_clock)
    host = gated_harness(tmp_path, url).host
    paused = await host.start("t", "gated", "Publish")
    with pytest.raises(RuntimeError, match="paused run"):
        await submit(host, store, "t", "gated", "Publish again", code_version="v1")
    assert store.claim("probe", code_version="v1", ttl_s=TTL) is None
    assert (await host.resume("t", {})).run_id == paused.run_id  # still paused


async def test_submit_checks_what_start_checks_and_queues_nothing_it_refuses(
    tmp_path, tmp_stores, fake_clock
):
    store = PostgresLeaseStore(tmp_stores.database, clock=fake_clock)
    host = greeter(tmp_path, tmp_stores.database)
    with pytest.raises(KeyError):
        await submit(host, store, "t", "nobody", "Hi", code_version="v1")
    with pytest.raises(ValueError):
        await submit(
            host, store, "t", "greeter", "Hi", code_version="v1", max_cost_usd=-1
        )
    with pytest.raises(NotImplementedError, match="#177"):
        await submit(host, store, "t", "greeter", "Hi", code_version="v1", timeout_s=5)
    assert store.claim("probe", code_version="v1", ttl_s=TTL) is None


async def test_answer_needs_a_paused_run(tmp_path, tmp_stores, fake_clock):
    store = PostgresLeaseStore(tmp_stores.database, clock=fake_clock)
    host = greeter(tmp_path, tmp_stores.database)
    await host.start("t", "greeter", "Hi")
    with pytest.raises(RuntimeError, match="no paused run"):
        await answer(host, store, "t", {})
    assert store.claim("probe", code_version="v1", ttl_s=TTL) is None


async def test_draining_waits_for_an_expired_lease_of_its_own_version(
    tmp_path, tmp_stores, fake_clock
):
    store = PostgresLeaseStore(tmp_stores.database, clock=fake_clock)
    host = greeter(tmp_path, tmp_stores.database)
    run_id = await submit(host, store, "old", "greeter", "Hi", code_version="v1")
    other = await submit(host, store, "new", "greeter", "Hi", code_version="v2")
    lost = store.claim("lost", code_version="v1", ttl_s=TTL)
    assert lost is not None and lost.run_id == run_id

    serving = asyncio.create_task(
        Worker(host, store, code_version="v1").serve(drain=True)
    )
    try:
        await asyncio.sleep(1.5)
        assert not serving.done()
        new_lease = store.claim("other", code_version="v2", ttl_s=TTL)
        assert new_lease is not None and new_lease.run_id == other
        fake_clock.advance(TTL + 1)
        await asyncio.wait_for(serving, 10)
        latest = host.backend.stamps.latest("old")
        assert latest is not None and latest[0] == run_id
    finally:
        serving.cancel()
        await asyncio.gather(serving, return_exceptions=True)


async def test_answer_refused_without_matching_worker_changes_no_rows(
    tmp_path, tmp_stores, fake_clock, monkeypatch
):
    from server.worker import NoWorker
    from tests.contract.test_leases import gated_harness

    url = tmp_stores.database
    host = gated_harness(tmp_path, url).host
    store = PostgresLeaseStore(url, clock=fake_clock)
    await submit(host, store, "t", "gated", "Publish", code_version="v1")
    lease, paused = await run_leased(host, store)
    store.release(lease)
    [request] = paused.requests
    before = rows(url)
    routed = []
    admission = store.answer

    def record_answer(thread_id, *args):
        routed.append(thread_id)
        return admission(thread_id, *args)

    monkeypatch.setattr(store, "answer", record_answer)
    with (
        store.worker_session("v2"),
        pytest.raises(NoWorker, match=r"just fork t --from 1"),
    ):
        await answer(
            host,
            store,
            "t",
            {
                request.approval_id: Decision(
                    approved=True, args_hash=request.args_hash, approver="operator"
                )
            },
        )
    assert rows(url) == before
    assert routed == ["t"]


def test_drain_and_answer_observe_one_order(tmp_stores, fake_clock):
    from contract.runs import RunRequest

    store = PostgresLeaseStore(tmp_stores.database, clock=fake_clock)
    request = RunRequest(run_id="r", agent="lead", task="hi", code_version="v1")
    with store.worker_session("v1") as drainer:
        assert store.answer("t", request, {}, fake_clock())
        assert not drainer.stop_if_idle()
        lease = store.claim("w", code_version="v1", ttl_s=TTL)
        assert lease is not None
        store.release(lease)
        assert drainer.stop_if_idle()
        assert not store.answer("t", request, {}, fake_clock())
    assert store.claim("w", code_version="v1", ttl_s=TTL) is None


def test_late_answer_keeps_a_response_to_a_newer_pause(tmp_stores, fake_clock):
    from contract.runs import RunRequest
    from ports.postgres import PostgresAnswerStore

    url = tmp_stores.database
    store = PostgresLeaseStore(url, clock=fake_clock)
    request = RunRequest(run_id="r", agent="lead", task="hi", code_version="v1")
    decision = Decision(approved=True, args_hash="hash", approver="operator")
    newer = {"r/newer": "interrupt-newer"}
    with store.worker_session("v1"):
        assert store.answer("t", request, {"r/newer": decision}, fake_clock())
        assert store.answer("t", request, {"r/earlier": decision}, fake_clock())

    # The serving worker prunes stale responses against the current checkpoint.
    answers = PostgresAnswerStore(url).deliver("t", newer, {}, fake_clock())
    assert set(answers) == {"r/newer"}


def test_enqueue_cannot_retag_an_existing_run(tmp_stores, fake_clock):
    store = PostgresLeaseStore(tmp_stores.database, clock=fake_clock)
    store.enqueue("t", "r", code_version="v1")
    with pytest.raises(RuntimeError):
        store.enqueue("t", "r", code_version="v2")
    assert store.claim("new", code_version="v2", ttl_s=TTL) is None
    claimed = store.claim("old", code_version="v1", ttl_s=TTL)
    assert claimed is not None and claimed.run_id == "r"


async def test_cancelling_an_active_worker_leaves_same_version_takeover(
    tmp_path, tmp_stores, fake_clock, monkeypatch
):
    store = PostgresLeaseStore(tmp_stores.database, clock=fake_clock)
    host = greeter(tmp_path, tmp_stores.database)
    entered = asyncio.Event()
    blocked = asyncio.Event()

    async def interrupted_resume(thread_id, answers):
        entered.set()
        await blocked.wait()

    monkeypatch.setattr(host, "resume", interrupted_resume)
    run_id = await submit(host, store, "t", "greeter", "Hi", code_version="v1")
    serving = asyncio.create_task(
        Worker(host, store, code_version="v1", ttl_s=TTL).serve()
    )
    try:
        await asyncio.wait_for(entered.wait(), 30)
    finally:
        serving.cancel()
        await asyncio.gather(serving, return_exceptions=True)

    assert store.claim("replacement", code_version="v1", ttl_s=TTL) is None
    fake_clock.advance(TTL + 1)
    assert store.claim("new", code_version="v2", ttl_s=TTL) is None
    replacement = store.claim("replacement", code_version="v1", ttl_s=TTL)
    assert replacement is not None and replacement.run_id == run_id


class Unrenewable:
    """A lease store whose renewals fail, as with a database the worker can't
    reach for them: it keeps claiming and releasing through `inner`."""

    def __init__(self, inner):
        self.inner = inner

    def enqueue(self, thread_id, run_id, *, code_version):
        self.inner.enqueue(thread_id, run_id, code_version=code_version)

    def claim(self, worker, *, code_version, ttl_s):
        return self.inner.claim(worker, code_version=code_version, ttl_s=ttl_s)

    def renew(self, lease, *, ttl_s):
        raise ConnectionError("renewals can't reach the database")

    def release(self, lease):
        self.inner.release(lease)


async def test_a_worker_that_cant_renew_stops_writing_once_its_lease_ends(
    tmp_path, tmp_stores, fake_clock
):
    url = tmp_stores.database
    store = PostgresLeaseStore(url, clock=fake_clock)
    harness, entered, release = blocking_harness(tmp_path, url)
    worker = Worker(harness.host, Unrenewable(store), code_version="v1", ttl_s=1.0)
    worker.renew_s = 0.1
    serving = asyncio.create_task(worker.serve())
    try:
        await submit(harness.host, store, "t", "lead", "Send x", code_version="v1")
        await asyncio.wait_for(entered.wait(), 30)
        await asyncio.sleep(1.5)  # past ttl_s with no renewal, nobody took over
        snapshot = rows(url)
        release.set()  # its tool returns: the step's result is not saved
        await asyncio.sleep(1.0)
        assert rows(url) == snapshot  # not even the step's error: the run lives on
    finally:
        serving.cancel()
        await asyncio.gather(serving, return_exceptions=True)
    fake_clock.advance(2.0)  # the lease, never released, expires
    _, status = await run_leased(harness.host, store, "w2")
    assert isinstance(status, Finished) and status.result.answer == "done"
