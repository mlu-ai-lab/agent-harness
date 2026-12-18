"""Edges of the lease table (S7, #53, ADR 0106) that DB11 leaves open.

Postgres only, on a fresh schema with a fake clock: the lease's token is the
thread's fence token, a stale lease changes nothing, and a run queued again
while its lease is held is claimed once that lease is released.
"""

import pytest

from contract.fence import StaleFence
from ports.postgres import PostgresLeaseStore, PostgresThreadLock, open_pool
from tests.contract.test_stores import rows
from tests.support import backends

pytestmark = pytest.mark.parametrize("tmp_stores", backends(None)[1:], indirect=True)

TTL = 10.0


def fence_token(url, thread_id):
    import psycopg

    with psycopg.connect(url) as db:
        row = db.execute(
            "SELECT token FROM thread_fences WHERE thread_id = %s", (thread_id,)
        ).fetchone()
    return None if row is None else row[0]


def test_a_claims_token_is_the_threads_fence_token(tmp_stores, fake_clock):
    url = tmp_stores.database
    store = PostgresLeaseStore(url, clock=fake_clock)
    lock = PostgresThreadLock(url)
    fence = lock.acquire("t")  # a direct start before workers ran the thread
    lock.release(fence)
    store.enqueue("t", "r", code_version="v1")
    lease = store.claim("w1", code_version="v1", ttl_s=TTL)
    assert lease is not None
    assert lease.token == fence.token + 1 == fence_token(url, "t")


def test_a_stale_lease_neither_renews_nor_releases_the_new_one(tmp_stores, fake_clock):
    url = tmp_stores.database
    store = PostgresLeaseStore(url, clock=fake_clock)
    store.enqueue("t", "r", code_version="v1")
    old = store.claim("w1", code_version="v1", ttl_s=TTL)
    fake_clock.advance(TTL + 1)
    new = store.claim("w2", code_version="v1", ttl_s=TTL)
    assert old is not None and new is not None
    snapshot = rows(url)
    store.release(old)
    with pytest.raises(StaleFence):
        store.renew(old, ttl_s=TTL)
    assert rows(url) == snapshot  # the new holder's lease is untouched
    fake_clock.advance(TTL - 1)
    assert store.claim("w3", code_version="v1", ttl_s=TTL) is None  # still w2's


def test_a_released_run_waits_until_it_is_queued_again(tmp_stores, fake_clock):
    store = PostgresLeaseStore(tmp_stores.database, clock=fake_clock)
    store.enqueue("t", "r", code_version="v1")
    lease = store.claim("w1", code_version="v1", ttl_s=TTL)
    assert lease is not None
    store.release(lease)  # it paused
    with pytest.raises(StaleFence):
        store.renew(lease, ttl_s=TTL)  # a released lease is no one's
    fake_clock.advance(TTL * 6)
    assert store.claim("w2", code_version="v1", ttl_s=TTL) is None
    store.enqueue("t", "r", code_version="v1")  # answered
    again = store.claim("w2", code_version="v1", ttl_s=TTL)
    assert again is not None and again.token > lease.token


def test_a_run_queued_while_its_lease_is_held_is_claimed_after_the_release(
    tmp_stores, fake_clock
):
    """An answer can arrive between the pause and the holder's release."""
    store = PostgresLeaseStore(tmp_stores.database, clock=fake_clock)
    store.enqueue("t", "r", code_version="v1")
    held = store.claim("w1", code_version="v1", ttl_s=TTL)
    assert held is not None
    store.enqueue("t", "r", code_version="v1")
    assert store.claim("w2", code_version="v1", ttl_s=TTL) is None  # still held
    store.release(held)
    taken = store.claim("w2", code_version="v1", ttl_s=TTL)
    assert taken is not None and (taken.thread_id, taken.run_id) == ("t", "r")


def test_renew_raises_once_another_execution_took_the_thread(tmp_stores, fake_clock):
    url = tmp_stores.database
    store = PostgresLeaseStore(url, clock=fake_clock)
    store.enqueue("t", "r", code_version="v1")
    lease = store.claim("w1", code_version="v1", ttl_s=TTL)
    assert lease is not None
    lock = PostgresThreadLock(url)
    lock.release(lock.acquire("t"))  # a direct start bumped the thread's token
    with pytest.raises(StaleFence):
        store.renew(lease, ttl_s=TTL)


def test_the_lease_table_takes_its_connections_from_a_shared_pool(
    tmp_stores, fake_clock
):
    pool = open_pool(tmp_stores.database, max_size=2)
    try:
        store = PostgresLeaseStore(tmp_stores.database, pool=pool, clock=fake_clock)
        store.enqueue("t", "r", code_version="v1")
        lease = store.claim("w1", code_version="v1", ttl_s=TTL)
        assert lease is not None
        assert store.renew(lease, ttl_s=TTL).token == lease.token
        store.release(lease)
        assert pool.get_stats()["connections_num"] <= 2
    finally:
        pool.close()


def test_another_run_is_not_queued_over_one_queued_or_held(tmp_stores, fake_clock):
    store = PostgresLeaseStore(tmp_stores.database, clock=fake_clock)
    store.enqueue("t", "r1", code_version="v1")
    with pytest.raises(RuntimeError, match="r1"):
        store.enqueue("t", "r2", code_version="v1")  # r1 waits for a worker
    held = store.claim("w1", code_version="v1", ttl_s=TTL)
    assert held is not None and held.run_id == "r1"
    with pytest.raises(RuntimeError, match="r1"):
        store.enqueue("t", "r2", code_version="v1")  # r1 runs
    store.enqueue("t", "r1", code_version="v1")  # r1 itself: queued again
    store.release(held)
    again = store.claim("w1", code_version="v1", ttl_s=TTL)
    assert again is not None and again.run_id == "r1"
    store.release(again)
    store.enqueue("t", "r2", code_version="v1")  # r1 is released: r2 may follow
    nxt = store.claim("w1", code_version="v1", ttl_s=TTL)
    assert nxt is not None and nxt.run_id == "r2"


def test_lease_and_request_rows_carry_the_thread_owners_tenant(tmp_stores, fake_clock):
    import psycopg

    from contract.runs import RunRequest
    from ports.postgres import PostgresRunRequests, PostgresThreadOwners

    url = tmp_stores.database
    PostgresThreadOwners(url).claim("t", tenant_id="acme", user_id="alice")
    PostgresRunRequests(url).put(
        "t", RunRequest(run_id="r", agent="a", task="x", code_version="v1")
    )
    PostgresLeaseStore(url, clock=fake_clock).enqueue("t", "r", code_version="v1")
    with psycopg.connect(url) as db:
        for table in ("run_leases", "run_requests"):
            row = db.execute(f"SELECT tenant_id FROM {table}").fetchone()
            assert row == ("acme",), table
