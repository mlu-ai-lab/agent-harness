"""Edges of the shared Postgres pool (#110, ADR 0085) that DB10 leaves open."""

import psycopg
import pytest
from psycopg_pool import ConnectionPool

from agents.harness import Harness
from agents.tools import tool
from ports.postgres import PostgresLedgerStore, PostgresThreadLock, open_pool
from runtimes.langgraph import LangGraphHost
from runtimes.wiring import Backend
from tests.support import ScriptedModel, backends, final

POSTGRES = backends(None)[1:]


@pytest.fixture
def pool(tmp_stores):
    shared = open_pool(tmp_stores.database, max_size=4)
    yield shared
    shared.close()


def advisory_locks(db: psycopg.Connection) -> int:
    row = db.execute(
        "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory'"
        " AND pid = pg_backend_pid()"
    ).fetchone()
    assert row is not None
    return row[0]


@pytest.mark.parametrize("tmp_stores", POSTGRES, indirect=True)
def test_open_pool_makes_connections_the_stores_and_the_saver_can_share(
    tmp_stores, pool
):
    with pool.connection() as db:
        assert db.autocommit
        assert db.prepare_threshold is None or db.prepare_threshold == 0


@pytest.mark.parametrize("tmp_stores", POSTGRES, indirect=True)
def test_a_store_refuses_a_pool_whose_connections_are_not_autocommit(tmp_stores):
    with (
        ConnectionPool(tmp_stores.database, min_size=1, open=True) as plain,
        pytest.raises(ValueError, match="autocommit"),
    ):
        PostgresLedgerStore(tmp_stores.database, pool=plain)


@pytest.mark.parametrize("tmp_stores", POSTGRES, indirect=True)
def test_backend_hands_its_pool_to_every_postgres_store(tmp_stores, pool):
    stores = Backend(tmp_stores.database, pool=pool)
    for name in ("ledger", "outbox", "stamps", "segments", "answers", "threads"):
        assert getattr(stores, name).pool is pool


def test_a_pool_needs_a_postgres_database(tmp_path):
    with pytest.raises(ValueError, match="Postgres"):
        Backend(tmp_path / "harness.sqlite", pool=object())


@pytest.mark.parametrize("tmp_stores", POSTGRES, indirect=True)
def test_a_lock_connection_the_server_dropped_never_goes_back_to_the_pool(
    tmp_stores, pool
):
    lock = PostgresThreadLock(tmp_stores.database, pool=pool)
    fence = lock.acquire("t")
    db, _key = lock.held[("t", fence.token)]
    with psycopg.connect(tmp_stores.database, autocommit=True) as admin:
        admin.execute("SELECT pg_terminate_backend(%s)", (db.info.backend_pid,))
    lock.release(fence)  # quiet, as without a pool
    again = lock.acquire("t")
    assert again.token == fence.token + 1
    lock.release(again)
    with pool.connection() as db:
        assert advisory_locks(db) == 0


@pytest.mark.parametrize("tmp_stores", POSTGRES, indirect=True)
def test_a_busy_thread_hands_its_lock_connection_back(tmp_stores, pool):
    lock = PostgresThreadLock(tmp_stores.database, pool=pool)
    fence = lock.acquire("t")
    for _ in range(6):  # more refusals than the pool has connections
        with pytest.raises(Exception, match="running elsewhere"):
            lock.acquire("t")
    lock.release(fence)
    assert pool.get_stats().get("requests_waiting", 0) == 0


@tool(risk="write")
def send(value: str) -> str:
    """Send a value."""
    return "sent " + value


@pytest.mark.parametrize("tmp_stores", POSTGRES, indirect=True)
async def test_a_harness_on_a_url_opens_one_pool_and_close_closes_it(
    tmp_path, tmp_stores
):
    lead = tmp_path / "lead.md"
    lead.write_text("---\ndescription: Answers\n---\nAnswer.\n")
    harness = Harness(
        [lead],
        model=ScriptedModel({("llm:0",): final("done")}),
        tools=[send],
        runtime="langgraph",
        home=tmp_path / "home",
        database=tmp_stores.database,
    )
    try:
        shared = harness.pool
        assert isinstance(shared, ConnectionPool)
        host = harness.host
        assert isinstance(host, LangGraphHost) and host.backend.pool is shared
        status = await harness.run("lead", "Answer", thread="t")
        assert status.result.answer == "done"
    finally:
        harness.close()
    assert shared.closed
    harness.close()  # twice is harmless


async def test_a_harness_on_sqlite_has_no_pool(tmp_path):
    lead = tmp_path / "lead.md"
    lead.write_text("---\ndescription: Answers\n---\nAnswer.\n")
    harness = Harness(
        [lead], model=ScriptedModel({("llm:0",): final("done")}), home=tmp_path
    )
    assert harness.pool is None
    harness.close()
