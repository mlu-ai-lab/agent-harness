"""DB10 (M2a, #110): every Postgres store on one shared psycopg_pool pool (ADR 0085).

The pool here makes its connections through `PoolConnection`; every other way to
connect (`psycopg.connect`, `psycopg.Connection.connect`) is forbidden while a
test watches, so a store or checkpointer that opens a connection of its own
fails. DB1–DB8 run unchanged on stores built with the pool.
"""

import time
from dataclasses import dataclass
from typing import Any, ClassVar
from uuid import uuid4

import psycopg
import pytest
from psycopg import pq
from psycopg_pool import ConnectionPool

import ports.postgres
from contract.fence import Fence, StaleFence, fenced
from contract.ledger import LedgerExtension
from kernel.agent import Registry, make_agent
from kernel.ports import Finished
from runtimes.langgraph import LangGraphHost
from tests.contract import test_stores as db
from tests.support import (
    ScriptBrain,
    ScriptedModel,
    Tools,
    backends,
    call,
    run_scope,
    spec,
)

POSTGRES = backends(None)[1:]
ORIGINAL_CONNECT = psycopg.Connection.__dict__["connect"]


class PoolConnection(psycopg.Connection):
    """The pool's connections: the one way to connect a watched test allows."""

    @classmethod
    def connect(cls, *args: Any, **kwargs: Any):
        return ORIGINAL_CONNECT.__func__(cls, *args, **kwargs)


class OwnConnection(AssertionError):
    pass


def forbid_own_connections(monkeypatch):
    def refuse(*args, **kwargs):
        raise OwnConnection("a store opened a connection of its own")

    monkeypatch.setattr(psycopg, "connect", refuse)
    monkeypatch.setattr(psycopg.Connection, "connect", classmethod(refuse))


APP = "harness-pool-" + uuid4().hex[:8]  # names this module's pooled connections


@pytest.fixture
def pool(tmp_stores):
    app = APP
    shared = ConnectionPool(
        tmp_stores.database,
        min_size=2,
        max_size=6,
        connection_class=PoolConnection,
        # LangGraph's own settings for its saver's connections (from_conn_string).
        kwargs={"application_name": app, "autocommit": True, "prepare_threshold": 0},
        open=True,
    )
    shared.wait()
    yield shared
    shared.close()


@dataclass(frozen=True)
class PooledStores:
    """`tmp_stores` for DB1–DB8, every store built with the shared pool."""

    database: str
    pool: Any
    backend: ClassVar[str] = "postgres"

    def _store(self, name):
        return getattr(ports.postgres, name)(self.database, pool=self.pool)

    ledger = property(lambda self: self._store("PostgresLedgerStore"))
    approvals = property(lambda self: self._store("PostgresApprovalStore"))
    pins = property(lambda self: self._store("PostgresPinStore"))
    attempts = property(lambda self: self._store("PostgresAttemptStore"))
    events = property(lambda self: self._store("PostgresOutboxStore"))
    recordings = property(lambda self: self._store("PostgresRecordingStore"))
    stamps = property(lambda self: self._store("PostgresStampLog"))
    segments = property(lambda self: self._store("PostgresSegmentStore"))
    answers = property(lambda self: self._store("PostgresAnswerStore"))
    lock = property(lambda self: self._store("PostgresThreadLock"))

    @property
    def checkpoints(self):
        return self.database


SUITES = [
    db.test_DB1_ledger_store,
    db.test_DB2_approval_store,
    db.test_DB3_pin_store_keeps_skills_and_mcp_tool_lists,
    db.test_DB4_attempt_store_counts_across_connections,
    db.test_DB5_outbox_store_dedupes_and_never_hides_a_commit,
    db.test_DB6_recording_store_and_run_records,
    db.test_DB7_langgraph_host_tables,
    db.test_DB8_one_holder_per_thread_and_tokens_grow,
]


@pytest.mark.parametrize("tmp_stores", POSTGRES, indirect=True)
@pytest.mark.parametrize("suite", SUITES, ids=lambda s: s.__name__.split("_")[1])
def test_DB10_db1_to_db8_pass_on_one_shared_pool(tmp_stores, pool, suite, monkeypatch):
    stores = PooledStores(database=tmp_stores.database, pool=pool)
    stores.ledger  # noqa: B018 - opening a store with a pool is the first check
    forbid_own_connections(monkeypatch)
    suite(stores)


def pooled_host(database, pool, model):
    brain = ScriptBrain(
        [[call("send", args={"value": "x"})]], tools=[spec("send", risk="write")]
    )
    agent = make_agent(
        brain,
        extensions=[
            LedgerExtension(ports.postgres.PostgresLedgerStore(database, pool=pool))
        ],
    )
    return LangGraphHost(
        Registry(agents={brain.name: agent}, run_step_budget=50),
        model=model,
        tools=Tools(),
        database=database,
        pool=pool,
    )


@pytest.mark.xfail(strict=True, reason="#110: pooled_host has no ArgsValidator")
@pytest.mark.parametrize("tmp_stores", POSTGRES, indirect=True)
async def test_DB10_a_store_given_a_pool_opens_no_connection_of_its_own(
    tmp_stores, pool, monkeypatch
):
    database = tmp_stores.database
    host = pooled_host(database, pool, ScriptedModel({}))
    forbid_own_connections(monkeypatch)
    status = await host.start("t", "test", "work")
    assert isinstance(status, Finished) and status.result.status == "done"
    stores = PooledStores(database=database, pool=pool)
    scope = run_scope("tool:0.0", thread="t2", run="r")
    stores.ledger.start("k1")
    assert stores.ledger.get("k1") is not None
    assert stores.events.append("e1", {"type": "A"}) >= 1
    assert stores.attempts.increment(scope) == 1
    fence = stores.lock.acquire("t2")
    stores.lock.release(fence)
    assert pool.get_stats()["pool_max"] == 6


@pytest.mark.parametrize("tmp_stores", POSTGRES, indirect=True)
def test_DB10_no_connection_returns_holding_a_lock_or_a_transaction(tmp_stores, pool):
    stores = PooledStores(database=tmp_stores.database, pool=pool)
    lock = stores.lock
    old = lock.acquire("t")
    lock.release(old)
    current = lock.acquire("t")
    with fenced(Fence(thread_id="t", token=old.token)), pytest.raises(StaleFence):
        stores.ledger.start("stale-key")  # rolls back inside a pooled connection
    with fenced(current):
        stores.ledger.start("good-key")
    lock.release(current)
    assert stores.ledger.get("stale-key") is None

    held = []
    try:
        for _ in range(pool.get_stats().get("pool_size", 2)):
            connection = pool.getconn(timeout=5)
            held.append(connection)
            assert connection.info.transaction_status == pq.TransactionStatus.IDLE
            locks = connection.execute(
                "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory'"
                " AND pid = pg_backend_pid()"
            ).fetchone()
            assert locks == (0,), "a session lock went back to the pool"
            connection.rollback()
    finally:
        for connection in held:
            pool.putconn(connection)


@pytest.mark.xfail(strict=True, reason="#110: pooled_host has no ArgsValidator")
@pytest.mark.parametrize("tmp_stores", POSTGRES, indirect=True)
async def test_DB10_closing_the_pool_closes_every_connection(tmp_stores, pool):
    database = tmp_stores.database
    host = pooled_host(database, pool, ScriptedModel({}))
    await host.start("t", "test", "work")
    PooledStores(database=database, pool=pool).ledger.start("k")
    pool.close()
    with psycopg.connect(database, autocommit=True) as watcher:
        for _ in range(50):
            left = watcher.execute(
                "SELECT count(*) FROM pg_stat_activity WHERE application_name = %s",
                (APP,),
            ).fetchone()
            if left == (0,):
                break
            time.sleep(0.1)
    assert left == (0,), "the pool left connections open"
