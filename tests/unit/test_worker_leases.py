"""Recovery edges around the worker's Postgres lease and its checkpoints."""

import asyncio
from contextlib import suppress

import pytest

from contract.fence import StaleFence, ThreadBusy
from kernel.ports import Paused
from ports.postgres import PostgresLeaseStore, PostgresThreadLock, open_pool
from server.worker import Worker, answer, submit
from tests.contract.test_leases import Seen, gated_harness, until
from tests.contract.test_stores import blocking_harness, rows
from tests.support import approve, postgres_schema


@pytest.fixture
def url():
    with postgres_schema() as database:
        yield database


def test_expired_lease_cannot_be_renewed_or_release_its_replacement(url, fake_clock):
    with open_pool(url) as pool:
        store = PostgresLeaseStore(url, pool=pool, clock=fake_clock)
        store.enqueue("t", "r", code_version="v1")
        old = store.claim("worker", code_version="v1", ttl_s=10)
        assert old is not None
        fake_clock.advance(10)
        with pytest.raises(StaleFence):
            store.renew(old, ttl_s=10)
        new = store.claim("worker", code_version="v1", ttl_s=10)
        assert new is not None and new.token > old.token
        store.release(old)
        assert store.renew(new, ttl_s=10).token == new.token


def test_direct_execution_and_lease_cannot_own_a_thread_at_once(url, fake_clock):
    lock = PostgresThreadLock(url)
    store = PostgresLeaseStore(url, clock=fake_clock)
    direct = lock.acquire("t")
    try:
        with pytest.raises(ThreadBusy):
            store.enqueue("t", "r", code_version="v1")
    finally:
        lock.release(direct)
    store.enqueue("t", "r", code_version="v1")
    lease = store.claim("worker", code_version="v1", ttl_s=10)
    assert lease is not None
    with pytest.raises(ThreadBusy):
        lock.acquire("t")
    store.release(lease)
    after = lock.acquire("t")
    lock.release(after)
    assert after.token > lease.token


async def test_submit_cannot_queue_against_a_superseded_thread_snapshot(
    url, fake_clock, tmp_path
):
    class ConcurrentExecution(PostgresLeaseStore):
        def enqueue(self, thread_id, run_id, *, code_version):
            lock = PostgresThreadLock(url)
            lock.release(lock.acquire(thread_id))
            super().enqueue(thread_id, run_id, code_version=code_version)

    store = ConcurrentExecution(url, clock=fake_clock)
    host = gated_harness(tmp_path, url).host
    with pytest.raises(ThreadBusy):
        await submit(host, store, "t", "gated", "Publish", code_version="v1")
    assert store.claim("probe", code_version="v1", ttl_s=10) is None


async def test_a_failed_heartbeat_stops_new_steps_at_expiry_without_a_takeover(
    url, fake_clock, tmp_path
):
    class LostHeartbeat(PostgresLeaseStore):
        def __init__(self):
            super().__init__(url, clock=fake_clock)
            self.claimed = False
            self.renewals: list[int] = []

        def claim(self, worker, *, code_version, ttl_s):
            if self.claimed:
                return None
            lease = super().claim(worker, code_version=code_version, ttl_s=ttl_s)
            self.claimed = lease is not None
            return lease

        def renew(self, lease, *, ttl_s):
            self.renewals.append(lease.token)
            raise OSError("worker lost its connection before renewal")

    store = LostHeartbeat()
    harness, entered, unblock = blocking_harness(tmp_path, url)
    host = Seen(harness.host)
    await submit(host, store, "t", "lead", "Send x", code_version="v1")
    worker = Worker(host, store, code_version="v1", ttl_s=10, renew_s=0.05)
    serving = asyncio.create_task(worker.serve())
    try:
        await asyncio.wait_for(entered.wait(), 10)
        await until(lambda: next(iter(store.renewals), None), "a failed heartbeat")
        fake_clock.advance(10)
        snapshot = rows(url)
        unblock.set()
        failure = await until(lambda: next(iter(host.raised), None), "lease expiry")
        assert isinstance(failure, StaleFence)
        assert rows(url) == snapshot
        assert not host.statuses
    finally:
        unblock.set()
        serving.cancel()
        with suppress(asyncio.CancelledError):
            await serving


async def test_takeover_can_start_before_first_checkpoint_under_queued_id(
    url, fake_clock, tmp_path
):
    retiring = asyncio.Event()

    class SlowHeartbeatShutdown(Worker):
        async def _renew(self, fence):
            try:
                await asyncio.Future()
            finally:
                retiring.set()
                await asyncio.Future()

    store = PostgresLeaseStore(url, clock=fake_clock)
    host = Seen(gated_harness(tmp_path, url).host)
    run_id = await submit(host, store, "t", "gated", "Publish", code_version="v1")
    assert store.claim("gone", code_version="v1", ttl_s=10) is not None
    fake_clock.advance(10)
    worker = SlowHeartbeatShutdown(host, store, code_version="v1")
    serving = asyncio.create_task(worker.serve())
    try:
        status = await until(lambda: next(iter(host.statuses), None), "pause")
        assert isinstance(status, Paused) and status.run_id == run_id
        await asyncio.wait_for(retiring.wait(), 10)
    finally:
        serving.cancel()
        with suppress(asyncio.CancelledError):
            await asyncio.wait_for(serving, 10)


async def test_takeover_after_pause_releases_without_running_past_it(
    url, fake_clock, tmp_path
):
    class LostRelease(PostgresLeaseStore):
        def release(self, lease):
            raise OSError("worker lost its connection before release")

    first = LostRelease(url, clock=fake_clock)
    host = Seen(gated_harness(tmp_path, url).host)
    run_id = await submit(host, first, "t", "gated", "Publish", code_version="v1")
    serving = asyncio.create_task(Worker(host, first, code_version="v1").serve())
    try:
        paused = await until(lambda: next(iter(host.statuses), None), "pause")
        assert isinstance(paused, Paused) and paused.run_id == run_id
    finally:
        serving.cancel()
        with suppress(asyncio.CancelledError):
            await serving

    store = PostgresLeaseStore(url, clock=fake_clock)
    fake_clock.advance(16)
    serving = asyncio.create_task(Worker(host, store, code_version="v1").serve())
    try:
        [request] = paused.requests

        def queue_answer():
            return answer(host, store, "t", {request.approval_id: approve(request)})

        async with asyncio.timeout(10):
            while True:
                try:
                    await queue_answer()
                    break
                except ThreadBusy:
                    await asyncio.sleep(0.05)
        done = await until(
            lambda: next((s for s in host.statuses if not isinstance(s, Paused)), None),
            "finished run",
        )
        assert done.run_id == run_id
        assert [s for s in host.statuses if isinstance(s, Paused)] == [paused]
    finally:
        serving.cancel()
        with suppress(asyncio.CancelledError):
            await serving
