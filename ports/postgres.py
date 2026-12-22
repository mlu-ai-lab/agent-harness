"""Every store on Postgres (ADR 0046): the one module that imports psycopg.

Each class implements the contract/ protocol its SQLite twin does, and every
one takes the same URL. The URL names the database; its `search_path` option
names the schema (tests: a fresh schema each). Opening a store migrates the
schema to every store's latest tables (`migrations`, #92).
Each operation takes its own autocommit connection: from the server's one shared
pool when a store is given it (`pool`, `open_pool`, #110, ADR 0085), otherwise a
short-lived one from the URL, as the SQLite stores do (ADR 0009); rows keep
contract/rows.py's encodings. Each write, and
the ledger read that decides a send, is one transaction that first checks the
fence in force (C6, `fenced_transaction`).
"""

import json
import os
import time
from collections.abc import AsyncGenerator, Callable, Generator, Mapping, Sequence
from contextlib import (
    AbstractAsyncContextManager,
    AbstractContextManager,
    asynccontextmanager,
    contextmanager,
)
from functools import partial
from threading import Lock
from typing import LiteralString, cast

from pydantic import JsonValue

from contract.approvals import ApprovalStore, SavedChoice
from contract.attempts import AttemptStore
from contract.audit import AuditLog
from contract.erasure_rows import (
    ERASURE_SCHEMA,
    MEMORY_SCOPES,
    RECHECK_SCHEMA,
    ErasureRows,
)
from contract.extras import MissingExtra
from contract.feedback import FeedbackStore
from contract.fence import (
    Fence,
    StaleFence,
    ThreadBusy,
    ThreadLock,
    check,
    fenced,
    in_force,
)
from contract.files import RunFiles
from contract.forks import ForkLog, ForkSource
from contract.inbox import (
    ENTRIES,
    READS,
    RUNS,
    UNREAD,
    InboxTransactions,
    Query,
    read_boundaries,
    record_boundary,
)
from contract.leases import Clock, Lease, LeaseStore, check_held
from contract.ledger import LedgerEntry, LedgerIndex, LedgerRecord, LedgerStore
from contract.migrations import Migration, advisory_key, migrate, version
from contract.notification_schema import NOTIFICATION_SCHEMA
from contract.outbox import (
    OutboxStore,
    StoredEvent,
    ThreadEvents,
    key_thread,
    prefix_end,
    stored_event,
    thread_prefix,
)
from contract.pinning import PinStore
from contract.real_data import DestinationUse
from contract.recording import RecordingStore, RunRecords
from contract.retention import (
    RUN_TABLES,
    THREAD_TABLES,
    EndedRun,
    RetentionStore,
    RetentionStub,
    RunContents,
    ended_run,
    latest_runs,
    retention_candidates,
    run_prefix,
    spent,
)
from contract.rows import (
    _AuditQueries,
    _FeedbackQueries,
    _FileQueries,
    _RecordingQueries,
    _StampQueries,
    _StartKeyQueries,
    answer_rows,
    api_key,
    approval_answer,
    approval_row,
    fork_source,
    json_text,
    ledger_entry,
    ledger_records,
    scope_key,
    still_open,
    timeline_fact,
)
from contract.runs import (
    AnswerStore,
    CallMarks,
    PauseChanged,
    RunRequest,
    RunRequests,
    SegmentStore,
    StampLog,
)
from contract.sandbox import SandboxIndex, SandboxLog
from contract.spend import SpendCall, spend_tenant
from contract.start_keys import StartKey, StartKeys
from contract.tenancy import APIKey, APIKeyRows, ThreadOwners
from contract.timeline import Fact, Kind, Timeline
from contract.tokens import (
    PENDING_AUTHORIZATIONS,
    PENDING_EXPIRY,
    MCPTokenRows,
    TokenKind,
    _PendingAuthorizationQueries,
)
from kernel.brain import Pins
from kernel.control import Boundary
from kernel.effects import Decision, EffectResult
from kernel.ids import RunScope

# The shared pool's type, for modules that may not import psycopg_pool (invariant 1).
# The SQLite backend imports these store definitions without opening Postgres.
# Keep the SDK import failure until a Postgres connection is requested.
try:
    import psycopg
    from psycopg import sql
    from psycopg.conninfo import conninfo_to_dict
    from psycopg.rows import tuple_row
    from psycopg_pool import ConnectionPool
except ModuleNotFoundError as error:
    _postgres_import_error = error
else:
    _postgres_import_error = None
    Pool = ConnectionPool


def _require_postgres() -> None:
    if _postgres_import_error is not None:
        raise MissingExtra("postgres") from _postgres_import_error


def postgres_destination(url: str) -> DestinationUse:
    """Report the network origin selected by libpq without exposing its DSN.

    Require one explicit TCP host and port in real-data deployments. Service
    files, hostaddr overrides and multi-host failover can select another origin.
    """
    _require_postgres()
    try:
        options = conninfo_to_dict(url)
    except psycopg.ProgrammingError:
        return DestinationUse("storage", "")
    host = options.get("host", "")
    port = options.get("port", "")
    if (
        not isinstance(host, str)
        or not host
        or not port
        or any(options.get(option) for option in ("hostaddr", "service"))
        or any(os.environ.get(key) for key in ("PGHOSTADDR", "PGSERVICE"))
    ):
        return DestinationUse("storage", "")
    authority = f"[{host}]" if ":" in host else host
    return DestinationUse("storage", f"postgresql://{authority}:{port}")


def open_pool(url: str, *, max_size: int = 16) -> ConnectionPool:
    """The server's one shared pool (#110, ADR 0085), open and ready.

    Its connections are autocommit with LangGraph's settings for its saver
    (`prepare_threshold=0`, as `PostgresSaver.from_conn_string` connects), and
    each is checked as it is taken, so one the server dropped while idle is
    replaced rather than failing an operation. A held fence keeps one connection
    out for its execution, so `max_size` bounds the executions one process runs
    at once, with room for their stores' calls. The caller closes it.
    """
    _require_postgres()
    pool = ConnectionPool(
        url,
        min_size=1,
        max_size=max_size,
        kwargs={"autocommit": True, "prepare_threshold": 0},
        check=ConnectionPool.check_connection,
        open=True,
    )
    try:
        pool.wait()
    except BaseException:
        pool.close()
        raise
    return pool


def _shared(db: psycopg.Connection) -> psycopg.Connection:
    """A pooled connection, refused unless it is what every store assumes."""
    if not db.autocommit or db.row_factory is not tuple_row:
        raise ValueError(
            "The shared pool's connections must be autocommit with tuple rows:"
            " open it with ports.postgres.open_pool"
        )
    return db


@contextmanager
def _connection(url: str, pool: ConnectionPool | None) -> Generator[psycopg.Connection]:
    """One operation's connection: the pool's, handed back after, or a new one
    from the URL, closed after."""
    _require_postgres()
    if pool is None:
        with psycopg.connect(url, autocommit=True) as db:
            yield db
        return
    with pool.connection() as db:
        yield _shared(db)


# A row's tenant (S3), as contract/sqlite.py's TENANT: its thread owner's, from
# the thread id given as the statement's last parameter; NULL when nobody owns it.
_TENANT: LiteralString = "(SELECT tenant_id FROM threads WHERE thread_id = %s)"
_LEDGER_TENANT: LiteralString = (
    "(SELECT t.tenant_id FROM ledger_scopes s JOIN threads t"
    " ON t.thread_id = s.thread_id WHERE s.key = %s)"
)

# The token of each thread's latest acquire (C6): the one every write checks.
_FENCES = (
    "CREATE TABLE IF NOT EXISTS thread_fences (thread_id TEXT PRIMARY KEY,"
    " token BIGINT NOT NULL)"
)
# An acquire's, or a lease claim's, next token for the thread (C6, S7).
_BUMP: LiteralString = (
    "INSERT INTO thread_fences VALUES (%s, 1) ON CONFLICT (thread_id)"
    " DO UPDATE SET token = thread_fences.token + 1 RETURNING token"
)


class _Store:
    """Opening a store migrates its schema, as the SQLite stores' file is
    migrated. A URL whose `search_path` names no existing schema is refused.

    `pool` (#110, ADR 0085): the server's one shared pool; a store given it opens
    no connection of its own. None: a connection per operation, from the URL.
    """

    # The store's tables as they stood when migrations began: part of the first
    # changes, never edited. A later table or column is a new change (`_LATER`).
    SCHEMA: tuple[LiteralString, ...] = ()

    def __init__(self, url: str, *, pool: ConnectionPool | None = None):
        self.url, self.pool = url, pool
        with self._db() as db:
            _schema(db)
            migrate(db, migrations())

    def _db(self) -> AbstractContextManager[psycopg.Connection]:
        return _connection(self.url, self.pool)

    @contextmanager
    def _fenced(self) -> Generator[psycopg.Connection]:
        with self._db() as db, fenced_transaction(db):
            yield db

    @contextmanager
    def _query(self, *, fenced: bool = False) -> Generator[Query]:
        with self._fenced() if fenced else self._db() as db:
            yield lambda sql, params: db.execute(
                cast(LiteralString, sql.replace("?", "%s")), params
            )


@contextmanager
def fenced_transaction(db: psycopg.Connection) -> Generator[None]:
    """The block as one transaction that first checks the fence in force, if
    any, against its thread's token (C6).

    The check reads the token row `FOR SHARE`, held to the commit: an acquire's
    bump waits for every write that read the old token to commit, and a write
    that reads after a bump sees the new token (READ COMMITTED re-reads a row
    it waited on). So no acquire lands between the check and the commit.
    Anything raised, `StaleFence` included, rolls the whole block back.
    """
    with db.transaction():
        _check_fence(db)
        yield


def _check_fence(db: psycopg.Connection) -> None:
    fence = in_force()
    if fence is not None:
        # A cursor of its own: the saver's connection returns dict rows.
        with db.cursor(row_factory=tuple_row) as cursor:
            row = cursor.execute(
                "SELECT token FROM thread_fences WHERE thread_id = %s FOR SHARE",
                (fence.thread_id,),
            ).fetchone()
        check(fence, None if row is None else row[0])
        check_held(fence)


class SpendPool(_Store):
    """The structural pool expected by the pinned Harness spend store."""

    @asynccontextmanager
    async def acquire(self) -> AsyncGenerator[_SpendConnection]:
        with self._db() as db:
            yield _SpendConnection(db)


class _SpendConnection:
    _isolation: LiteralString = "SET TRANSACTION ISOLATION LEVEL READ COMMITTED"

    def __init__(self, db: psycopg.Connection):
        self.db = db

    @asynccontextmanager
    async def transaction(self) -> AsyncGenerator[None]:
        # Set isolation before the fence SELECT. PostgreSQL forbids a late SET.
        with self.db.transaction():
            self.db.execute(self._isolation)
            _check_fence(self.db)
            # The pinned store omits our tenant column. Its column default
            # observes this setting only for the lifetime of the transaction.
            self.db.execute(
                "SELECT set_config('agent_harness.spend_tenant', %s, true)",
                (spend_tenant.get() or "",),
            )
            yield

    async def execute(self, query: str, *args: object) -> None:
        if query == self._isolation:
            return
        if query.startswith("CREATE"):
            raise RuntimeError("Spend tables must be installed by Harness migrations")
        with psycopg.RawCursor(self.db, row_factory=tuple_row) as cursor:
            if query.startswith("DELETE"):
                # Upstream's expiry sweep runs after its transaction commits.
                with fenced_transaction(self.db):
                    cursor.execute(query.encode(), args)
            else:
                cursor.execute(query.encode(), args)

    async def fetch(self, query: str, *args: object) -> Sequence[Sequence[object]]:
        with psycopg.RawCursor(self.db, row_factory=tuple_row) as cursor:
            return cursor.execute(query.encode(), args).fetchall()

    async def fetchrow(self, query: str, *args: object) -> Sequence[object] | None:
        with psycopg.RawCursor(self.db, row_factory=tuple_row) as cursor:
            return cursor.execute(query.encode(), args).fetchone()

    async def fetchval(self, query: str, *args: object) -> object:
        row = await self.fetchrow(query, *args)
        return None if row is None else row[0]


class PostgresLedgerStore(_Store, LedgerStore, LedgerIndex):
    """One row per idempotency key, as SQLiteLedgerStore keeps it.

    `finish` and `clear` touch only a row still `started`; under READ COMMITTED
    a write that waited on another's row lock re-checks that condition on the
    committed row, so a done entry is never overwritten or cleared (C1).
    """

    SCHEMA = (
        "CREATE TABLE IF NOT EXISTS ledger (key TEXT PRIMARY KEY,"
        " status TEXT NOT NULL, result TEXT,"
        " CHECK ((status = 'started' AND result IS NULL)"
        " OR (status = 'done' AND result IS NOT NULL)))",
        "CREATE TABLE IF NOT EXISTS ledger_scopes (key TEXT PRIMARY KEY,"
        " thread_id TEXT NOT NULL, run_id TEXT NOT NULL, path TEXT NOT NULL,"
        " tool TEXT NOT NULL)",
        "CREATE INDEX IF NOT EXISTS ledger_scopes_run"
        " ON ledger_scopes (thread_id, run_id)",
    )

    def get(self, key: str) -> LedgerEntry | None:
        """Fenced like a write: `_claim` reads the row to decide whether to send
        (C6, ADR 0060). With no fence in force it is a plain read."""
        with self._fenced() if in_force() else self._db() as db:
            row = db.execute(
                "SELECT status, result FROM ledger WHERE key=%s", (key,)
            ).fetchone()
        return None if row is None else ledger_entry(*row)

    def start(self, key: str) -> None:
        with self._fenced() as db:
            inserted = db.execute(
                "INSERT INTO ledger (key, status, result, tenant_id)"
                " VALUES (%s, 'started', NULL, " + _LEDGER_TENANT + ")"
                " ON CONFLICT DO NOTHING RETURNING key",
                (key, key),
            ).fetchone()
        if inserted is None:
            raise KeyError(key)

    def finish(self, key: str, result: EffectResult) -> None:
        with self._fenced() as db:
            db.execute(
                "UPDATE ledger SET status='done', result=%s"
                " WHERE key=%s AND status='started'",
                (result.model_dump_json(exclude={"status"}), key),
            )

    def clear(self, key: str) -> None:
        with self._fenced() as db:
            db.execute("DELETE FROM ledger WHERE key=%s AND status='started'", (key,))

    def record(self, key: str, scope: RunScope, tool: str) -> None:
        with self._fenced() as db:
            db.execute(
                "INSERT INTO ledger_scopes (key, thread_id, run_id, path, tool,"
                " tenant_id) VALUES (%s, %s, %s, %s, %s, " + _TENANT + ")"
                " ON CONFLICT DO NOTHING",
                (key, *scope_key(scope), tool, scope.thread_id),
            )

    def reserve_client(self, key: str, session: str, public: str) -> None:
        """Fill the execution slot once, while the tool's ledger entry is live."""
        with self._fenced() as db:
            db.execute(
                "UPDATE ledger SET client_execution = %s"
                " WHERE key = %s AND status = 'started' AND client_execution IS NULL",
                (json.dumps([session, public]), key),
            )

    def client_execution(self, key: str) -> tuple[str, str] | None:
        with self._fenced() if in_force() else self._db() as db:
            row = db.execute(
                "SELECT client_execution FROM ledger WHERE key = %s", (key,)
            ).fetchone()
        if row is None or row[0] is None:
            return None
        session, public = json.loads(row[0])
        return session, public

    def under(self, scope: RunScope) -> list[LedgerRecord]:
        with self._db() as db:
            rows = db.execute(
                "SELECT s.path, s.tool, l.status, l.result FROM ledger_scopes s"
                " JOIN ledger l ON l.key = s.key WHERE s.thread_id=%s AND s.run_id=%s",
                (scope.thread_id, scope.run_id),
            ).fetchall()
        return ledger_records(rows, scope)


class PostgresApprovalStore(_Store, ApprovalStore):
    """One answer per run scope, a decision or a question's saved choice (F9); the
    first one recorded is kept."""

    SCHEMA = (
        "CREATE TABLE IF NOT EXISTS approvals (thread_id TEXT NOT NULL,"
        " run_id TEXT NOT NULL, path TEXT NOT NULL,"
        " args_hash TEXT NOT NULL, approved BOOLEAN NOT NULL,"
        " approver TEXT NOT NULL, message TEXT,"
        " PRIMARY KEY (thread_id, run_id, path))",
    )

    def get(self, scope: RunScope) -> Decision | SavedChoice | None:
        with self._db() as db:
            row = db.execute(
                "SELECT args_hash, approved, approver, message, choice FROM approvals"
                " WHERE thread_id=%s AND run_id=%s AND path=%s",
                scope_key(scope),
            ).fetchone()
        return None if row is None else approval_answer(row)

    def put(self, scope: RunScope, decision: Decision | SavedChoice) -> None:
        with self._fenced() as db:
            db.execute(
                "INSERT INTO approvals (thread_id, run_id, path, args_hash, approved,"
                " approver, message, choice, tenant_id)"
                " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, " + _TENANT + ")"
                " ON CONFLICT DO NOTHING",
                (*scope_key(scope), *approval_row(decision), scope.thread_id),
            )


class PostgresPinStore(_Store, PinStore):
    """Pins by run scope; the first pin written for a scope is kept."""

    SCHEMA = (
        "CREATE TABLE IF NOT EXISTS pins (thread_id TEXT, run_id TEXT, path TEXT,"
        " pins TEXT NOT NULL, PRIMARY KEY (thread_id, run_id, path))",
    )

    def get(self, scope: RunScope) -> Pins | None:
        with self._db() as db:
            row = db.execute(
                "SELECT pins FROM pins WHERE thread_id=%s AND run_id=%s AND path=%s",
                scope_key(scope),
            ).fetchone()
        return None if row is None else Pins.model_validate_json(row[0])

    def put(self, scope: RunScope, pins: Pins) -> None:
        with self._fenced() as db:
            db.execute(
                "INSERT INTO pins (thread_id, run_id, path, pins, tenant_id)"
                " VALUES (%s, %s, %s, %s, " + _TENANT + ") ON CONFLICT DO NOTHING",
                (*scope_key(scope), pins.model_dump_json(), scope.thread_id),
            )


class PostgresAttemptStore(_Store, AttemptStore):
    """A counter per run scope; one upsert, so concurrent bumps lose no count."""

    SCHEMA = (
        "CREATE TABLE IF NOT EXISTS attempts (thread_id TEXT, run_id TEXT, path TEXT,"
        " attempt INTEGER NOT NULL, PRIMARY KEY (thread_id, run_id, path))",
    )

    def increment(self, scope: RunScope) -> int:
        with self._fenced() as db:
            row = db.execute(
                "INSERT INTO attempts (thread_id, run_id, path, attempt, tenant_id)"
                " VALUES (%s, %s, %s, 1, " + _TENANT + ") ON CONFLICT"
                " (thread_id, run_id, path) DO UPDATE"
                " SET attempt = attempts.attempt + 1 RETURNING attempt",
                (*scope_key(scope), scope.thread_id),
            ).fetchone()
        assert row is not None  # an upsert always returns its row
        return row[0]


class PostgresCallMarks(_Store, CallMarks):
    """A count per model step's run scope (ADR 0062); one upsert, so concurrent
    marks lose no count, committed before the call starts."""

    SCHEMA = (
        "CREATE TABLE IF NOT EXISTS model_call_marks (thread_id TEXT, run_id TEXT,"
        " path TEXT, calls INTEGER NOT NULL, PRIMARY KEY (thread_id, run_id, path))",
    )

    def count(self, scope: RunScope) -> int:
        with self._db() as db:
            row = db.execute(
                "SELECT calls FROM model_call_marks WHERE thread_id = %s"
                " AND run_id = %s AND path = %s",
                scope_key(scope),
            ).fetchone()
        return 0 if row is None else row[0]

    def mark(self, scope: RunScope) -> int:
        with self._fenced() as db:
            row = db.execute(
                "INSERT INTO model_call_marks (thread_id, run_id, path, calls,"
                " tenant_id) VALUES (%s, %s, %s, 1, " + _TENANT + ") ON CONFLICT"
                " (thread_id, run_id, path) DO UPDATE"
                " SET calls = model_call_marks.calls + 1 RETURNING calls",
                (*scope_key(scope), scope.thread_id),
            ).fetchone()
        assert row is not None  # an upsert always returns its row
        return row[0]

    def spend_calls(
        self, scope: RunScope, calls: list[SpendCall] | None
    ) -> list[SpendCall]:
        with self._fenced() as db:
            if calls is None:
                row = db.execute(
                    "SELECT spend_calls FROM model_call_marks"
                    " WHERE thread_id = %s AND run_id = %s AND path = %s",
                    scope_key(scope),
                ).fetchone()
                return (
                    []
                    if row is None or row[0] is None
                    else [SpendCall.model_validate(item) for item in json.loads(row[0])]
                )
            db.execute(
                "INSERT INTO model_call_marks (thread_id, run_id, path, calls, spend_calls, tenant_id)"
                " VALUES (%s, %s, %s, 0, %s, " + _TENANT + ")"
                " ON CONFLICT (thread_id, run_id, path) DO UPDATE"
                " SET spend_calls = excluded.spend_calls",
                (
                    *scope_key(scope),
                    json.dumps([call.model_dump(mode="json") for call in calls]),
                    scope.thread_id,
                ),
            )
            return calls


class PostgresOutboxStore(_Store, OutboxStore, ThreadEvents):
    """`outbox(seq, key, event)`: one row per key, numbered densely in commit order.

    A Postgres sequence hands out numbers before commit, so concurrent writers
    would commit out of order and a reader tailing `after=N` would skip the late
    one. Instead `append` takes the table's EXCLUSIVE lock (readers still read),
    looks the key up, numbers a new row MAX(seq) + 1 and commits, all in one
    transaction: the write lock SQLite's BEGIN IMMEDIATE gives. One writer at a
    time, so n + 1 never commits before n, and a duplicate takes no number.
    A retention stub keeps the last number of the run whose events it deleted
    (S9), and new numbers start above every stub's, so a deleted number is never
    handed out again, as SQLite's AUTOINCREMENT never does.
    """

    SCHEMA = (
        "CREATE TABLE IF NOT EXISTS outbox (seq BIGINT PRIMARY KEY,"
        " key TEXT NOT NULL UNIQUE, event TEXT NOT NULL)",
    )

    def append(self, key: str, event: dict[str, JsonValue]) -> int:
        with self._fenced() as db:
            db.execute("LOCK TABLE outbox IN EXCLUSIVE MODE")
            row = db.execute("SELECT seq FROM outbox WHERE key=%s", (key,)).fetchone()
            if row is None:
                row = db.execute(
                    "INSERT INTO outbox (seq, key, event, at, tenant_id)"
                    " SELECT GREATEST(COALESCE(MAX(seq), 0),"
                    " (SELECT COALESCE(MAX(last_seq), 0) FROM retention_stubs)) + 1,"
                    " %s, %s, %s, " + _TENANT + " FROM outbox RETURNING seq",
                    (key, json_text(event), time.time(), key_thread(key)),
                ).fetchone()
        assert row is not None  # found, or inserted and returned
        return row[0]

    def read(self, after: int = 0) -> list[dict[str, JsonValue]]:
        with self._db() as db:
            rows = db.execute(
                "SELECT event FROM outbox WHERE seq > %s ORDER BY seq", (after,)
            ).fetchall()
        return [json.loads(event) for (event,) in rows]

    def thread(
        self, thread_id: str, after: int = 0, *, tenant_id: str | None = None
    ) -> list[StoredEvent]:
        prefix = thread_prefix(thread_id)
        with self._db() as db:
            rows = db.execute(
                "SELECT seq, key, event FROM outbox"
                ' WHERE seq > %s AND key COLLATE "C" >= %s AND key COLLATE "C" < %s'
                " AND (%s::text IS NULL OR tenant_id = %s) ORDER BY seq",
                (after, prefix, prefix_end(prefix), tenant_id, tenant_id),
            ).fetchall()
        return [stored_event(*row) for row in rows]


class PostgresRecordingStore(_Store, _RecordingQueries, RecordingStore, RunRecords):
    """Recordings, run starts and decisions, as SQLiteRecordingStore keeps them.

    Every write keeps the first row for its key. Text the store sorts by is
    compared byte by byte (`COLLATE "C"`), as SQLite does, whatever the server's
    locale.
    """

    _insert_first = "INSERT"
    _first_conflict = " ON CONFLICT DO NOTHING"
    _ask_order = "seq"

    SCHEMA = (
        'CREATE TABLE IF NOT EXISTS recordings (thread_id TEXT COLLATE "C" NOT NULL,'
        ' run_id TEXT NOT NULL, path TEXT COLLATE "C" NOT NULL,'
        " attempt INTEGER NOT NULL,"
        " kind TEXT NOT NULL CHECK (kind IN ('model', 'tool')),"
        " request_hash TEXT NOT NULL, result TEXT NOT NULL,"
        " PRIMARY KEY (thread_id, run_id, path, attempt))",
        "CREATE INDEX IF NOT EXISTS recordings_run ON recordings (run_id)",
        "CREATE TABLE IF NOT EXISTS recorded_runs (run_id TEXT PRIMARY KEY,"
        " thread_id TEXT NOT NULL, agent TEXT NOT NULL, task TEXT NOT NULL,"
        " max_cost_usd DOUBLE PRECISION)",
        "CREATE TABLE IF NOT EXISTS recorded_asks"
        " (seq BIGINT GENERATED ALWAYS AS IDENTITY, thread_id TEXT NOT NULL,"
        " run_id TEXT NOT NULL, path TEXT NOT NULL, approval_id TEXT NOT NULL,"
        " args_hash TEXT NOT NULL, decision TEXT,"
        " PRIMARY KEY (thread_id, run_id, path, approval_id))",
        "CREATE INDEX IF NOT EXISTS recorded_asks_run ON recorded_asks (run_id, seq)",
    )

    def keep_boundary(self, scope: RunScope, boundary: Boundary) -> None:
        with self._query(fenced=True) as query:
            record_boundary(query, scope, boundary.model_dump_json())

    def boundaries(self, thread_id: str, run_id: str):
        with self._query() as query:
            return read_boundaries(query, thread_id, run_id)


class PostgresStampLog(_Store, _StampQueries, StampLog):
    """The stamps each thread's latest run recorded, as SQLiteStampLog keeps them
    (K9). Also keeps the `waiting` paths a clean pause saves (#80)."""

    SCHEMA = (
        "CREATE TABLE IF NOT EXISTS langgraph_runs (thread_id TEXT PRIMARY KEY,"
        " run_id TEXT NOT NULL, waiting TEXT NOT NULL DEFAULT '[]')",
        "CREATE TABLE IF NOT EXISTS langgraph_stamps (thread_id TEXT NOT NULL,"
        " run_id TEXT NOT NULL, path TEXT NOT NULL, idx INTEGER NOT NULL,"
        " stamp TEXT NOT NULL, PRIMARY KEY (thread_id, run_id, path, idx))",
    )


class PostgresSegmentStore(_Store, SegmentStore):
    """The segment a thread's current run is in, as SQLiteSegmentStore keeps it."""

    SCHEMA = (
        "CREATE TABLE IF NOT EXISTS langgraph_segments"
        " (thread_id TEXT PRIMARY KEY, segment INTEGER NOT NULL)",
    )

    def first(self, thread_id: str) -> int:
        return self._run(
            thread_id,
            "INSERT INTO langgraph_segments (thread_id, segment, tenant_id)"
            " VALUES (%s, 0, " + _TENANT + ") ON CONFLICT (thread_id)"
            " DO UPDATE SET segment = 0 RETURNING segment",
        )

    def next(self, thread_id: str) -> int:
        return self._run(
            thread_id,
            "INSERT INTO langgraph_segments (thread_id, segment, tenant_id)"
            " VALUES (%s, 0, " + _TENANT + ") ON CONFLICT (thread_id)"
            " DO UPDATE SET segment = langgraph_segments.segment + 1"
            " RETURNING segment",
        )

    def _run(self, thread_id: str, upsert: LiteralString) -> int:
        with self._fenced() as db:
            row = db.execute(upsert, (thread_id, thread_id)).fetchone()
        assert row is not None  # an upsert always returns its row
        return row[0]


class PostgresAnswerStore(_Store, AnswerStore):
    """Typed answers and their arrival times, as SQLiteAnswerStore keeps them.

    `deliver` is one transaction, so a kill saves every answer it was given or
    none of them. `received_at` is `DOUBLE PRECISION`, SQLite's REAL.
    """

    SCHEMA = (
        "CREATE TABLE IF NOT EXISTS langgraph_answers (thread_id TEXT NOT NULL,"
        " approval_id TEXT NOT NULL, answer TEXT NOT NULL,"
        " received_at DOUBLE PRECISION NOT NULL,"
        " PRIMARY KEY (thread_id, approval_id))",
    )

    def deliver(
        self,
        thread_id: str,
        open_ids: Mapping[str, str],
        given: Mapping[str, object],
        now: float,
    ) -> dict[str, tuple[JsonValue, float]]:
        with self._fenced() as db, db.cursor() as cursor:
            _save_answers(cursor, thread_id, given, now)
            saved = cursor.execute(
                "SELECT approval_id, answer, received_at FROM langgraph_answers"
                " WHERE thread_id = %s",
                (thread_id,),
            ).fetchall()
            closed = [(thread_id, a) for a, _, _ in saved if a not in open_ids]
            cursor.executemany(
                "DELETE FROM langgraph_answers WHERE thread_id = %s AND approval_id = %s",
                closed,
            )
        return still_open(saved, open_ids)


def _save_answers(
    cursor: psycopg.Cursor, thread_id: str, given: Mapping[str, object], now: float
) -> None:
    rows = answer_rows(thread_id, given, now)
    cursor.executemany(
        "INSERT INTO langgraph_answers (thread_id, approval_id, answer,"
        " received_at, tenant_id) VALUES (%s, %s, %s, %s, " + _TENANT + ")"
        " ON CONFLICT (thread_id, approval_id) DO UPDATE SET"
        " answer = excluded.answer, received_at = excluded.received_at",
        [(*row, thread_id) for row in rows],
    )


def _schema(db: psycopg.Connection) -> object:
    """The connection's schema; a URL whose search_path names none is refused."""
    schema = _fetched(db.execute("SELECT current_schema()"))
    if schema is None:  # no schema on the search_path exists
        raise ValueError("The database URL's search_path names no existing schema")
    return schema


def _lock_key(db: psycopg.Connection, kind: str, name: str) -> int:
    """A signed 64-bit advisory lock key for `name` in the connection's schema."""
    return advisory_key(_schema(db), kind, name)


def _fetched(cursor: psycopg.Cursor) -> object:
    """The one value a one-row, one-column query returned."""
    row = cursor.fetchone()
    assert row is not None  # a SELECT of one expression returns one row
    return row[0]


@contextmanager
def one_at_a_time(
    url: str, name: str, *, pool: ConnectionPool | None = None
) -> Generator[None]:
    """Run the block while no other process runs a block of this `name` in the
    URL's schema: a session advisory lock, for one-off setup such as LangGraph's
    checkpoint migrations, which two first opens would race.

    A waiter polls with `pg_try_advisory_lock` rather than block in
    `pg_advisory_lock`: a blocked statement is an open transaction, which the
    holder's `CREATE INDEX CONCURRENTLY` would wait for, a deadlock through
    this client that the server can't see. With `pool`, the lock's connection
    is the pool's, unlocked before it goes back.
    """
    with _connection(url, pool) as db:
        key = _lock_key(db, "once", name)
        while not _locked(db, key):
            time.sleep(0.02)
        try:
            yield
        finally:
            _unlock(db, key)


def _locked(db: psycopg.Connection, key: int) -> bool:
    """Take the session advisory lock `key` if no other session holds it."""
    return bool(_fetched(db.execute("SELECT pg_try_advisory_lock(%s)", (key,))))


def _unlock(db: psycopg.Connection, key: int) -> None:
    """Release `key` before the connection closes or goes back to a pool: a
    closed connection's locks drop only once the server notices, and the next
    holder must not see them. A connection whose unlock fails is closed, so it
    never carries the lock back to a pool: one already lost has dropped its
    locks; any other error is raised."""
    if db.closed:
        return
    try:
        db.execute("SELECT pg_advisory_unlock(%s)", (key,))
    except BaseException as error:
        db.close()
        if not isinstance(error, psycopg.OperationalError):
            raise


class PostgresThreadLock(_Store, ThreadLock):
    """A session advisory lock on a connection held for the execution, plus a
    token row per thread (C6, ADR 0050, ADR 0060).

    The lock is keyed by the schema and the thread, so tests in other schemas
    on one server never conflict. The server drops it when its connection
    drops, even while its holder runs on; the next `acquire` then bumps the
    token, and every write under the old fence raises `StaleFence`.

    With a pool, the lock's connection is taken out of it for the execution
    (`getconn`) and goes back only at `release`, unlocked; one whose unlock
    failed goes back closed, and the pool replaces it.
    """

    def __init__(
        self, url: str, *, pool: ConnectionPool | None = None, idle_only: bool = False
    ):
        super().__init__(url, pool=pool)
        self.idle_only = idle_only
        # Each fence's lock connection and key, until its release.
        self.held: dict[tuple[str, int], tuple[psycopg.Connection, int]] = {}

    def acquire(self, thread_id: str) -> Fence:
        db = self._take()
        try:
            key = _lock_key(db, "thread", thread_id)
            if not _locked(db, key):
                raise ThreadBusy(f"Thread {thread_id!r} is running elsewhere")
        except ThreadBusy:
            self._give_back(db)
            raise
        except BaseException:
            db.close()  # it may hold the lock: never reused
            self._give_back(db)
            raise
        try:
            # Retention must leave queued and recoverable runs alone. Claims
            # take this advisory lock while they publish the lease token.
            if (
                self.idle_only
                and db.execute(
                    "SELECT 1 FROM run_leases WHERE thread_id = %s"
                    " AND (queued OR token IS NOT NULL)",
                    (thread_id,),
                ).fetchone()
            ):
                raise ThreadBusy(f"Thread {thread_id!r} is queued or leased")
            row = db.execute(_BUMP, (thread_id,)).fetchone()
        except BaseException:
            _unlock(db, key)
            self._give_back(db)
            raise
        assert row is not None  # an upsert always returns its row
        self.held[(thread_id, row[0])] = (db, key)
        return Fence(thread_id=thread_id, token=row[0])

    def release(self, fence: Fence) -> None:
        """Never raises for a connection the server already dropped."""
        held = self.held.pop((fence.thread_id, fence.token), None)
        if held is not None:
            db, key = held
            try:
                _unlock(db, key)
            finally:
                self._give_back(db)

    def _take(self) -> psycopg.Connection:
        """The connection a fence holds: out of the pool until its release, or
        a new one from the URL."""
        if self.pool is None:
            return psycopg.connect(self.url, autocommit=True)
        db = self.pool.getconn()
        try:
            return _shared(db)
        except BaseException:
            self.pool.putconn(db)
            raise

    def _give_back(self, db: psycopg.Connection) -> None:
        """Close the connection, or hand it back to the pool, which replaces one
        that is closed."""
        if self.pool is None:
            db.close()
        else:
            self.pool.putconn(db)


class PostgresSandboxLog(_Store, SandboxLog, SandboxIndex):
    """SQLiteSandboxLog on Postgres (F7, ADR 0096). An identity column numbers the
    appends; a run's appends come from its one execution (C6), so the order
    it reads is the order its commands finished."""

    def append(self, scope: RunScope, command: JsonValue) -> None:
        with self._fenced() as db:
            db.execute(
                "INSERT INTO sandbox_log (thread_id, run_id, path, command, tenant_id)"
                " VALUES (%s, %s, %s, %s, " + _TENANT + ") ON CONFLICT DO NOTHING",
                (*scope_key(scope), json_text(command), scope.thread_id),
            )

    def commands(self, thread_id: str, run_id: str) -> list[JsonValue]:
        with self._db() as db:
            rows = db.execute(
                "SELECT command FROM sandbox_log WHERE thread_id = %s AND run_id = %s"
                " ORDER BY seq",
                (thread_id, run_id),
            ).fetchall()
        return [json.loads(command) for (command,) in rows]

    def track(
        self,
        name: str,
        backend: str,
        expires_at: float,
        *,
        thread_id: str | None = None,
    ) -> None:
        with self._fenced() as db:
            db.execute(
                "INSERT INTO sandboxes (name, backend, expires_at, tenant_id)"
                " VALUES (%s, %s, %s, " + _TENANT + ")"
                " ON CONFLICT (name) DO UPDATE SET backend = excluded.backend,"
                " expires_at = excluded.expires_at, built = FALSE",
                (name, backend, expires_at, thread_id),
            )

    def built(self, name: str) -> None:
        with self._fenced() as db:
            db.execute("UPDATE sandboxes SET built = TRUE WHERE name = %s", (name,))

    def building(self, name: str) -> bool:
        with self._db() as db:
            row = db.execute(
                "SELECT built FROM sandboxes WHERE name = %s", (name,)
            ).fetchone()
        return row is not None and not row[0]

    def touch(self, name: str, expires_at: float) -> None:
        with self._fenced() as db:
            db.execute(
                "UPDATE sandboxes SET expires_at = %s WHERE name = %s",
                (expires_at, name),
            )

    def untrack(self, name: str) -> None:
        with self._fenced() as db:
            db.execute("DELETE FROM sandboxes WHERE name = %s", (name,))

    def tracked(self, name: str) -> str | None:
        with self._db() as db:
            row = db.execute(
                "SELECT backend FROM sandboxes WHERE name = %s", (name,)
            ).fetchone()
        return None if row is None else row[0]

    def expired(self, backend: str, now: float) -> list[str]:
        with self._db() as db:
            rows = db.execute(
                "SELECT name FROM sandboxes WHERE backend = %s AND expires_at <= %s"
                ' ORDER BY name COLLATE "C"',
                (backend, now),
            ).fetchall()
        return [name for (name,) in rows]


class PostgresRunFiles(_Store, _FileQueries, RunFiles):
    """Tools' full outputs over the agent's limit, with their run (F5), as
    SQLiteRunFiles keeps them: a step that runs again writes its file again."""

    _file_slice = "substring(data FROM ?::int FOR coalesce(?::int, length(data)))"


class PostgresInboxStore(_Store, InboxTransactions):
    """Durable input and run control (K10)."""

    lock_row = " FOR UPDATE"

    @contextmanager
    def _inbox_db(self, *, write: bool) -> Generator[Query]:
        with self._fenced() if write else self._db() as db:
            yield lambda sql, params: db.execute(
                cast(LiteralString, sql.replace("?", "%s")), params
            )


class PostgresAuditLog(_Store, _AuditQueries, AuditLog):
    """`audit(...)`: one row per line, never rewritten (S3)."""

    _audit_tenant_param = "?::text"


class PostgresFeedbackStore(_Store, _FeedbackQueries, FeedbackStore):
    """Feedback on runs, as SQLiteFeedbackStore keeps it (E4)."""


class PostgresThreadOwners(_Store, ThreadOwners):
    """Each thread's owner, as SQLiteThreadOwners keeps it (S3)."""

    def claim(self, thread_id: str, *, tenant_id: str, user_id: str) -> str:
        with self._db() as db:
            db.execute(
                "INSERT INTO threads (thread_id, tenant_id, user_id, created_at)"
                " VALUES (%s, %s, %s, %s) ON CONFLICT DO NOTHING",
                (thread_id, tenant_id, user_id, time.time()),
            )
            row = db.execute(
                "SELECT tenant_id FROM threads WHERE thread_id = %s", (thread_id,)
            ).fetchone()
        assert row is not None  # inserted, or there already
        return row[0]

    def owner(self, thread_id: str) -> str | None:
        with self._db() as db:
            row = db.execute(
                "SELECT tenant_id FROM threads WHERE thread_id = %s", (thread_id,)
            ).fetchone()
        return None if row is None else row[0]

    def user_owner(self, thread_id: str, *, tenant_id: str) -> str | None:
        with self._db() as db:
            row = db.execute(
                "SELECT user_id FROM threads WHERE thread_id = %s AND tenant_id = %s",
                (thread_id, tenant_id),
            ).fetchone()
        return None if row is None else row[0]


class PostgresAPIKeys(_Store, APIKeyRows):
    """API key records and digests, as SQLiteAPIKeys keeps them (S3)."""

    def add(self, key: APIKey, digest: str) -> None:
        with self._db() as db:
            db.execute(
                "INSERT INTO api_keys (key_id, digest, user_id, tenant_id, created_at,"
                " revoked_at) VALUES (%s, %s, %s, %s, %s, %s)",
                (
                    key.key_id,
                    digest,
                    key.user_id,
                    key.tenant_id,
                    key.created_at,
                    key.revoked_at,
                ),
            )

    def find(self, digest: str) -> APIKey | None:
        with self._db() as db:
            row = db.execute(
                "SELECT key_id, user_id, tenant_id, created_at, revoked_at"
                " FROM api_keys WHERE digest = %s",
                (digest,),
            ).fetchone()
        return None if row is None else api_key(row)

    def revoke(self, key_id: str, at: float) -> None:
        with self._db() as db:
            db.execute(
                "UPDATE api_keys SET revoked_at = %s"
                " WHERE key_id = %s AND revoked_at IS NULL",
                (at, key_id),
            )


class PostgresMCPTokenRows(_Store, _PendingAuthorizationQueries, MCPTokenRows):
    """Sealed MCP OAuth blobs, as SQLiteMCPTokenRows keeps them (S4)."""

    def get(
        self, *, server: str, user_id: str, tenant_id: str, kind: TokenKind
    ) -> bytes | None:
        with self._db() as db:
            row = db.execute(
                "SELECT sealed FROM mcp_tokens WHERE server = %s AND user_id = %s"
                " AND tenant_id = %s AND kind = %s",
                (server, user_id, tenant_id, kind),
            ).fetchone()
        return None if row is None else bytes(row[0])

    def put(
        self,
        *,
        server: str,
        user_id: str,
        tenant_id: str,
        kind: TokenKind,
        sealed: bytes,
    ) -> None:
        with self._db() as db:
            db.execute(
                "INSERT INTO mcp_tokens (server, user_id, tenant_id, kind, sealed,"
                " updated_at) VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (server,"
                " user_id, tenant_id, kind) DO UPDATE SET sealed = EXCLUDED.sealed,"
                " updated_at = EXCLUDED.updated_at",
                (server, user_id, tenant_id, kind, sealed, time.time()),
            )


class PostgresStartKeys(_Store, _StartKeyQueries, StartKeys):
    """Start keys, as SQLiteStartKeys keeps them (S5)."""


# Changes made after the first ones, oldest first: append, never edit or reorder.
_LATER: tuple[LiteralString, ...] = (
    # ADR 0080: a run's context and an ask gone stale.
    "ALTER TABLE recorded_runs ADD COLUMN IF NOT EXISTS context TEXT",
    "ALTER TABLE recorded_asks ADD COLUMN IF NOT EXISTS stale TEXT",
    # F5 (#163): tools' full outputs over the agent's limit (`PostgresRunFiles`).
    "CREATE TABLE IF NOT EXISTS run_files (thread_id TEXT NOT NULL,"
    " run_id TEXT NOT NULL, path TEXT NOT NULL, data BYTEA NOT NULL,"
    " PRIMARY KEY (thread_id, run_id, path))",
    # F7 (#160): contained commands and the sandboxes the harness made.
    "CREATE TABLE IF NOT EXISTS sandbox_log (seq BIGINT GENERATED ALWAYS AS"
    " IDENTITY PRIMARY KEY, thread_id TEXT NOT NULL, run_id TEXT NOT NULL,"
    " path TEXT NOT NULL, command TEXT NOT NULL, UNIQUE (thread_id, run_id, path))",
    "CREATE TABLE IF NOT EXISTS sandboxes (name TEXT PRIMARY KEY,"
    " backend TEXT NOT NULL, expires_at DOUBLE PRECISION NOT NULL,"
    " built BOOLEAN NOT NULL DEFAULT FALSE)",
    # ADR 0095 (#184): the state a run that continued its thread started from.
    "ALTER TABLE recorded_runs ADD COLUMN IF NOT EXISTS previous TEXT",
    # S3 (#176, ADR 0105): thread owners, API keys, the audit trail, and every run
    # row's tenant, in contract/sqlite.py's TENANCY order.
    "CREATE TABLE IF NOT EXISTS threads (thread_id TEXT PRIMARY KEY,"
    " tenant_id TEXT NOT NULL, user_id TEXT NOT NULL,"
    " created_at DOUBLE PRECISION NOT NULL)",
    "CREATE TABLE IF NOT EXISTS api_keys (key_id TEXT PRIMARY KEY,"
    " digest TEXT NOT NULL UNIQUE, user_id TEXT NOT NULL, tenant_id TEXT NOT NULL,"
    " created_at DOUBLE PRECISION NOT NULL, revoked_at DOUBLE PRECISION)",
    "CREATE TABLE IF NOT EXISTS audit (seq BIGINT GENERATED ALWAYS AS IDENTITY"
    " PRIMARY KEY, at DOUBLE PRECISION NOT NULL, who TEXT, tenant_id TEXT,"
    " action TEXT NOT NULL, thread_id TEXT, run_id TEXT, outcome TEXT NOT NULL,"
    " detail TEXT NOT NULL)",
    "CREATE INDEX IF NOT EXISTS audit_tenant ON audit (tenant_id, seq)",
    "ALTER TABLE approvals ADD COLUMN IF NOT EXISTS tenant_id TEXT",
    "ALTER TABLE pins ADD COLUMN IF NOT EXISTS tenant_id TEXT",
    "ALTER TABLE outbox ADD COLUMN IF NOT EXISTS tenant_id TEXT",
    "ALTER TABLE ledger ADD COLUMN IF NOT EXISTS tenant_id TEXT",
    "ALTER TABLE ledger_scopes ADD COLUMN IF NOT EXISTS tenant_id TEXT",
    "ALTER TABLE recordings ADD COLUMN IF NOT EXISTS tenant_id TEXT",
    "ALTER TABLE recorded_runs ADD COLUMN IF NOT EXISTS tenant_id TEXT",
    "ALTER TABLE recorded_asks ADD COLUMN IF NOT EXISTS tenant_id TEXT",
    "ALTER TABLE attempts ADD COLUMN IF NOT EXISTS tenant_id TEXT",
    "ALTER TABLE model_call_marks ADD COLUMN IF NOT EXISTS tenant_id TEXT",
    "ALTER TABLE langgraph_runs ADD COLUMN IF NOT EXISTS tenant_id TEXT",
    "ALTER TABLE langgraph_stamps ADD COLUMN IF NOT EXISTS tenant_id TEXT",
    "ALTER TABLE langgraph_segments ADD COLUMN IF NOT EXISTS tenant_id TEXT",
    "ALTER TABLE langgraph_answers ADD COLUMN IF NOT EXISTS tenant_id TEXT",
    "ALTER TABLE run_files ADD COLUMN IF NOT EXISTS tenant_id TEXT",
    "ALTER TABLE sandbox_log ADD COLUMN IF NOT EXISTS tenant_id TEXT",
    "ALTER TABLE sandboxes ADD COLUMN IF NOT EXISTS tenant_id TEXT",
    # F9 (#132, ADR 0110): a question's answer, beside the decisions.
    "ALTER TABLE approvals ADD COLUMN IF NOT EXISTS choice TEXT",
    # S4 (#103, ADR 0119): MCP OAuth tokens and client records, sealed per tenant.
    "CREATE TABLE IF NOT EXISTS mcp_tokens (server TEXT NOT NULL,"
    " user_id TEXT NOT NULL, tenant_id TEXT NOT NULL, kind TEXT NOT NULL,"
    " sealed BYTEA NOT NULL, updated_at DOUBLE PRECISION NOT NULL,"
    " PRIMARY KEY (server, user_id, tenant_id, kind))",
    # F8: schema from pydantic-ai-harness 0.82.0, spend_limits/_postgres.py (MIT).
    "CREATE TABLE IF NOT EXISTS spend_counters ("
    "key_sha256 TEXT PRIMARY KEY, key BYTEA NOT NULL, usd_nanos BIGINT NOT NULL,"
    " tokens BIGINT NOT NULL, requests BIGINT NOT NULL, unpriced BIGINT NOT NULL,"
    " expires_at TIMESTAMPTZ,"
    " tenant_id TEXT DEFAULT NULLIF(current_setting('agent_harness.spend_tenant', true), ''))",
    "CREATE INDEX IF NOT EXISTS spend_counters_expiry ON spend_counters (expires_at)"
    " WHERE expires_at IS NOT NULL",
    "CREATE TABLE IF NOT EXISTS spend_dedup ("
    "marker_sha256 TEXT PRIMARY KEY, expires_at TIMESTAMPTZ NOT NULL,"
    " tenant_id TEXT DEFAULT NULLIF(current_setting('agent_harness.spend_tenant', true), ''))",
    "CREATE INDEX IF NOT EXISTS spend_dedup_expiry ON spend_dedup (expires_at)",
    "ALTER TABLE model_call_marks ADD COLUMN IF NOT EXISTS spend_calls TEXT",
    # S8 (#51, ADR 0122): the run timeline and each fork's source.
    "CREATE TABLE IF NOT EXISTS timeline (seq BIGINT GENERATED ALWAYS AS IDENTITY"
    " PRIMARY KEY, thread_id TEXT NOT NULL, run_id TEXT NOT NULL,"
    " path TEXT NOT NULL, kind TEXT NOT NULL, fact TEXT NOT NULL, tenant_id TEXT,"
    " UNIQUE (thread_id, run_id, path, kind))",
    "CREATE TABLE IF NOT EXISTS forks (run_id TEXT PRIMARY KEY,"
    " thread_id TEXT NOT NULL, source_thread TEXT NOT NULL,"
    " source_run TEXT NOT NULL, from_step INTEGER NOT NULL, tenant_id TEXT)",
    # E1 (ADR 0135): add public effect data without rewriting existing rows.
    "ALTER TABLE recordings ADD COLUMN IF NOT EXISTS effect TEXT",
    "ALTER TABLE recordings ADD COLUMN IF NOT EXISTS replayable BOOLEAN NOT NULL DEFAULT TRUE",
    "ALTER TABLE recorded_runs ADD COLUMN IF NOT EXISTS trace_id TEXT",
    "ALTER TABLE recorded_runs ADD COLUMN IF NOT EXISTS finished TEXT",
    "ALTER TABLE recorded_runs ADD COLUMN IF NOT EXISTS redact BOOLEAN DEFAULT FALSE",
    # S7 (#53, ADR 0106): one lease row per thread, and the queued runs' requests.
    "CREATE TABLE IF NOT EXISTS run_leases (thread_id TEXT PRIMARY KEY,"
    " run_id TEXT NOT NULL, code_version TEXT NOT NULL, queued BOOLEAN NOT NULL,"
    " worker TEXT, token BIGINT, expires_at DOUBLE PRECISION, tenant_id TEXT)",
    "CREATE TABLE IF NOT EXISTS run_requests (thread_id TEXT NOT NULL,"
    " run_id TEXT NOT NULL, request TEXT NOT NULL, tenant_id TEXT,"
    " PRIMARY KEY (thread_id, run_id))",
    # S5 (#181, ADR 0120): the start keys behind Idempotency-Key and webhook ids.
    "CREATE TABLE IF NOT EXISTS start_keys (tenant_id TEXT NOT NULL,"
    " key TEXT NOT NULL, request TEXT NOT NULL, thread_id TEXT NOT NULL,"
    " after_seq BIGINT NOT NULL, run_id TEXT, claimed_at DOUBLE PRECISION NOT NULL,"
    " PRIMARY KEY (tenant_id, key))",
    # S9 (#128, ADR 0140): when each event was stored, so a run's end has a time;
    # events stored before count as stored when this change ran. Then the stubs,
    # each with its run's last outbox number, which new numbers start above.
    "ALTER TABLE outbox ADD COLUMN IF NOT EXISTS at DOUBLE PRECISION",
    "UPDATE outbox SET at = extract(epoch FROM now()) WHERE at IS NULL",
    "CREATE TABLE IF NOT EXISTS retention_stubs (thread_id TEXT NOT NULL,"
    " run_id TEXT NOT NULL, tenant_id TEXT, ledger_keys TEXT NOT NULL,"
    " cost_usd DOUBLE PRECISION, ended_at DOUBLE PRECISION NOT NULL,"
    " last_seq BIGINT, PRIMARY KEY (thread_id, run_id))",
    "CREATE INDEX IF NOT EXISTS retention_stubs_last_seq ON retention_stubs (last_seq)",
    # F3 (#164, ADR 0142): the built-in memory, Harness 0.82's PostgresMemoryStore
    # schema for its default table, so its own setup finds it made and skips.
    "CREATE TABLE IF NOT EXISTS agent_memory (path TEXT PRIMARY KEY, content TEXT"
    " NOT NULL, version BIGINT NOT NULL DEFAULT 1, last_operation_id TEXT,"
    " write_metadata JSONB)",
    'CREATE INDEX IF NOT EXISTS agent_memory_path_idx ON agent_memory (path COLLATE "C")',
    "CREATE TABLE IF NOT EXISTS agent_memory_operations (id TEXT PRIMARY KEY,"
    " fingerprint TEXT NOT NULL, version TEXT, existed BOOLEAN NOT NULL,"
    " completed BOOLEAN NOT NULL)",
    "CREATE SEQUENCE IF NOT EXISTS agent_memory_versions MINVALUE 0 START 0",
    "CREATE TABLE IF NOT EXISTS agent_memory_metadata (id BOOLEAN PRIMARY KEY"
    " DEFAULT TRUE CHECK (id), versions_initialized BOOLEAN NOT NULL)",
    # S3 (ADR 0105): every row a run writes carries its tenant; the provider tags
    # each memory and receipt with its scope's (ADR 0142). The metadata row is
    # only the library's one-off upgrade flag, never needed on tables made here.
    "ALTER TABLE agent_memory ADD COLUMN IF NOT EXISTS tenant_id TEXT",
    "ALTER TABLE agent_memory_operations ADD COLUMN IF NOT EXISTS tenant_id TEXT",
    "ALTER TABLE agent_memory_metadata ADD COLUMN IF NOT EXISTS tenant_id TEXT",
    # K10 (#177): input, lifecycle and the durable boundary recording.
    RUNS,
    ENTRIES.format(identity="BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY"),
    UNREAD,
    READS,
    # E4 (#178, ADR 0144): feedback on runs, per tenant.
    "CREATE TABLE IF NOT EXISTS feedback (seq BIGINT GENERATED ALWAYS AS IDENTITY"
    " PRIMARY KEY, thread_id TEXT NOT NULL, run_id TEXT NOT NULL,"
    " tenant_id TEXT NOT NULL, user_id TEXT NOT NULL,"
    " rating DOUBLE PRECISION NOT NULL, labels TEXT NOT NULL, comment TEXT,"
    " at DOUBLE PRECISION NOT NULL)",
    "CREATE INDEX IF NOT EXISTS feedback_run ON feedback"
    " (tenant_id, thread_id, run_id, seq)",
    "ALTER TABLE recorded_runs ADD COLUMN IF NOT EXISTS input_message TEXT",
    'CREATE INDEX IF NOT EXISTS outbox_key_c ON outbox (key COLLATE "C")',
    "CREATE INDEX IF NOT EXISTS outbox_retention_at ON outbox (at)"
    " WHERE strpos(event, '\"RUN_FINISHED\"') > 0",
    PENDING_AUTHORIZATIONS.format(timestamp="DOUBLE PRECISION", blob="BYTEA"),
    PENDING_EXPIRY,
    # ADR 0191 (#235): durable retry scheduling and the terminal retry error.
    "ALTER TABLE run_leases ADD COLUMN IF NOT EXISTS failures INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE run_leases ADD COLUMN IF NOT EXISTS retry_at DOUBLE PRECISION",
    "ALTER TABLE run_requests ADD COLUMN IF NOT EXISTS worker_error TEXT",
    # F22 (ADR 0204–0206): durable deadline and per-effect app reservation.
    "ALTER TABLE ledger ADD COLUMN IF NOT EXISTS client_execution TEXT",
    "ALTER TABLE inbox_runs ADD COLUMN IF NOT EXISTS client_deadline DOUBLE PRECISION",
    "CREATE INDEX IF NOT EXISTS inbox_client_deadline ON inbox_runs (client_deadline)"
    " WHERE phase = 'paused' AND client_deadline IS NOT NULL",
    *NOTIFICATION_SCHEMA,
    *ERASURE_SCHEMA,
    "ALTER TABLE recorded_runs ADD COLUMN IF NOT EXISTS real_data BOOLEAN NOT NULL DEFAULT FALSE",
    MEMORY_SCOPES,
    *RECHECK_SCHEMA,
)

# In contract/sqlite.py's order; the versions differ where the schemas do.
_CHANGES = [
    Migration(v=v, sql=sql)
    for v, sql in enumerate(
        (
            # The first changes: every table as it stood when migrations began.
            _FENCES,
            *PostgresApprovalStore.SCHEMA,
            *PostgresPinStore.SCHEMA,
            *PostgresOutboxStore.SCHEMA,
            *PostgresLedgerStore.SCHEMA,
            *PostgresRecordingStore.SCHEMA,
            *PostgresAttemptStore.SCHEMA,
            *PostgresCallMarks.SCHEMA,
            *PostgresStampLog.SCHEMA,
            *PostgresSegmentStore.SCHEMA,
            *PostgresAnswerStore.SCHEMA,
            *_LATER,
        ),
        start=1,
    )
]


def schema_version(url: str, *, pool: ConnectionPool | None = None) -> int:
    """The version the database at `url` is at, only read (the inspector, #51)."""
    with _connection(url, pool) as db:
        return version(db)


def migrations() -> list[Migration]:
    """Every Postgres store's schema as numbered changes, oldest first (#92)."""
    return list(_CHANGES)


class PostgresTimeline(_Store, Timeline):
    """The run timeline, as SQLiteTimeline keeps it (S8)."""

    def note(
        self, scope: RunScope, kind: Kind, fact: dict[str, JsonValue], *, first: bool
    ) -> None:
        conflict: LiteralString = (
            " ON CONFLICT DO NOTHING"
            if first
            else " ON CONFLICT (thread_id, run_id, path, kind)"
            " DO UPDATE SET fact = excluded.fact"
        )
        with self._fenced() as db:
            db.execute(
                "INSERT INTO timeline (thread_id, run_id, path, kind, fact, tenant_id)"
                " VALUES (%s, %s, %s, %s, %s, " + _TENANT + ")" + conflict,
                (*scope_key(scope), kind, json_text(fact), scope.thread_id),
            )

    def facts(self, thread_id: str, *, tenant_id: str | None = None) -> list[Fact]:
        with self._db() as db:
            rows = db.execute(
                "SELECT seq, run_id, path, kind, fact FROM timeline"
                " WHERE thread_id = %s AND (%s::text IS NULL OR tenant_id = %s)"
                " ORDER BY seq",
                (thread_id, tenant_id, tenant_id),
            ).fetchall()
        return [timeline_fact(row) for row in rows]


class PostgresForkLog(_Store, ForkLog):
    """Each fork's source, as SQLiteForkLog keeps it (S8)."""

    def put(self, thread_id: str, run_id: str, source: ForkSource) -> None:
        with self._fenced() as db:
            db.execute(
                "INSERT INTO forks (run_id, thread_id, source_thread, source_run,"
                " from_step, tenant_id) VALUES (%s, %s, %s, %s, %s, " + _TENANT + ")"
                " ON CONFLICT DO NOTHING",
                (
                    run_id,
                    thread_id,
                    source.thread_id,
                    source.run_id,
                    source.from_step,
                    thread_id,
                ),
            )

    def source(self, run_id: str) -> ForkSource | None:
        with self._db() as db:
            row = db.execute(
                "SELECT source_thread, source_run, from_step FROM forks"
                " WHERE run_id = %s",
                (run_id,),
            ).fetchone()
        return None if row is None else fork_source(row)


def migrated(url: str) -> None:
    """Migrate the URL's schema to every store's latest tables, as opening a
    store does: for a store that isn't ours, Harness's memory (F3)."""
    with _connection(url, None) as db:
        _schema(db)
        migrate(db, migrations())


class AsyncPool:
    """An asyncpg-style pool over psycopg, for Harness's `PostgresMemoryStore`
    (F3, ADR 0142), which takes one: `acquire()` yields a connection with
    `transaction`, `execute`, `fetchval`, `fetchrow` and `fetch` taking `$n`
    parameters, which psycopg's raw cursors read as they are. Each acquire opens
    one autocommit connection from the URL and closes it after, as a store with
    no shared pool does (ADR 0009)."""

    def __init__(self, url: str):
        _require_postgres()
        self.url = url

    @asynccontextmanager
    async def acquire(self) -> AsyncGenerator[_RawConnection]:
        async with await psycopg.AsyncConnection.connect(
            self.url, autocommit=True
        ) as db:
            yield _RawConnection(db)

    async def memories(self, prefix: str, *, limit: int) -> list[tuple[str, str]]:
        """The latest memory files below `prefix`, path and content, in one
        consistent read (F3)."""
        async with self.acquire() as db:
            rows = await db.fetch(
                'SELECT path, content FROM agent_memory WHERE path COLLATE "C" >= $1'
                ' AND path COLLATE "C" < $2'
                ' ORDER BY version DESC, path COLLATE "C" LIMIT $3',
                prefix,
                prefix + "\x7f",
                limit,
            )
        return [(str(path), str(content)) for path, content in rows]

    async def own_memory_scope(self, tenant: str, prefix: str) -> None:
        async with self.acquire() as db:
            await db.execute(
                "INSERT INTO memory_scope_owners (prefix, tenant_id) VALUES ($1, $2)"
                " ON CONFLICT DO NOTHING",
                prefix,
                tenant,
            )

    async def tag(self, tenant: str, path: str | None, operation: str) -> None:
        """Mark a memory file and its operation receipt as `tenant`'s (U63)."""
        async with self.acquire() as db, db.transaction():
            if path is not None:
                await db.execute(
                    "UPDATE agent_memory SET tenant_id = $1 WHERE path = $2",
                    tenant,
                    path,
                )
            await db.execute(
                "UPDATE agent_memory_operations SET tenant_id = $1 WHERE id = $2",
                tenant,
                operation,
            )


class _RawConnection:
    def __init__(self, db: psycopg.AsyncConnection):
        self.db = db

    def transaction(self) -> AbstractAsyncContextManager[object]:
        return self.db.transaction()

    async def execute(self, query: LiteralString, *args: object) -> None:
        await self.fetch(query, *args, rows=False)

    async def fetchrow(self, query: LiteralString, *args: object) -> tuple | None:
        found = await self.fetch(query, *args)
        return found[0] if found else None

    async def fetchval(self, query: LiteralString, *args: object) -> object:
        row = await self.fetchrow(query, *args)
        return None if row is None else row[0]

    async def fetch(
        self, query: LiteralString, *args: object, rows: bool = True
    ) -> list[tuple]:
        async with psycopg.AsyncRawCursor(self.db) as cursor:
            await cursor.execute(query, args)
            return await cursor.fetchall() if rows and cursor.description else []


class PostgresErasureStore(_Store):
    @contextmanager
    def _lock(self, tenant: str, code: str) -> Generator[bool]:
        with self._db() as db, db.transaction():
            row = db.execute(
                "SELECT pg_try_advisory_xact_lock(hashtextextended(current_schema() || ':erasure', 0))"
            ).fetchone()
            yield bool(row and row[0])

    def rows(self) -> ErasureRows:
        return ErasureRows(
            self._query, partial(self._query, fenced=True), self._lock, postgres=True
        )


class PostgresRetentionStore(_Store, RetentionStore, RunContents):
    """The retention job's stubs and deletes, as SQLiteRetentionStore makes them
    (S9, ADR 0140). `forget` locks the outbox as `append` does and keeps the
    run's last outbox number in its stub, so no number is handed out twice."""

    def put(self, stub: RetentionStub) -> None:
        with self._fenced() as db:
            _put_stub(db, stub)

    def get(self, thread_id: str, run_id: str) -> RetentionStub | None:
        with self._db() as db:
            row = db.execute(
                "SELECT tenant_id, ledger_keys, cost_usd, ended_at FROM"
                " retention_stubs WHERE thread_id = %s AND run_id = %s",
                (thread_id, run_id),
            ).fetchone()
        if row is None:
            return None
        return RetentionStub(
            thread_id=thread_id,
            run_id=run_id,
            tenant_id=row[0],
            ledger_keys=json.loads(row[1]),
            cost_usd=row[2],
            ended_at=row[3],
        )

    def ended(self, thread_id: str | None = None) -> list[EndedRun]:
        """Each run's last outbox row, grouped by the key's thread and run."""
        prefix = '["' if thread_id is None else thread_prefix(thread_id)
        upper = "[#" if thread_id is None else prefix_end(prefix)
        with self._db() as db:
            rows = db.execute(
                "SELECT o.key, o.event, o.at, o.tenant_id FROM outbox o JOIN"
                ' (SELECT max(seq) AS seq FROM outbox WHERE key COLLATE "C" >= %s'
                ' AND key COLLATE "C" < %s'
                " GROUP BY (key::jsonb)->>0, (key::jsonb)->>1)"
                " last ON last.seq = o.seq ORDER BY o.seq",
                (prefix, upper),
            ).fetchall()
        return latest_runs([ended_run(*row) for row in rows])

    def ended_before(self, cutoff: float) -> list[EndedRun]:
        with self._db() as db:
            rows = db.execute(
                "SELECT seq, key, event, at, tenant_id FROM outbox"
                " WHERE at <= %s AND strpos(event, '\"RUN_FINISHED\"') > 0"
                ' AND key COLLATE "C" >= \'["\' AND key COLLATE "C" < \'[#\' ORDER BY seq',
                (cutoff,),
            ).fetchall()

            def has_later(lower: str, upper: str, seq: int) -> bool:
                return (
                    db.execute(
                        'SELECT 1 FROM outbox WHERE key COLLATE "C" >= %s'
                        ' AND key COLLATE "C" < %s AND seq > %s LIMIT 1',
                        (lower, upper, seq),
                    ).fetchone()
                    is not None
                )

            return retention_candidates(rows, has_later)

    def forget(self, run: EndedRun) -> bool:
        ids = (run.thread_id, run.run_id)
        prefix = run_prefix(*ids)
        bounds = (prefix, prefix_end(prefix))
        with self._fenced() as db:
            db.execute("LOCK TABLE outbox IN EXCLUSIVE MODE")
            (last_seq,) = db.execute(
                'SELECT max(seq) FROM outbox WHERE key COLLATE "C" >= %s'
                ' AND key COLLATE "C" < %s',
                bounds,
            ).fetchone() or (None,)
            if last_seq is None:
                return False  # another job forgot it first
            keys = db.execute(
                "SELECT s.key, s.path FROM ledger_scopes s JOIN ledger l"
                " ON l.key = s.key WHERE s.thread_id = %s AND s.run_id = %s"
                ' ORDER BY s.path COLLATE "C", s.key COLLATE "C"',
                ids,
            ).fetchall()
            with db.cursor() as cursor:
                cursor.executemany(
                    "UPDATE ledger SET result = CASE WHEN status = 'done' THEN %s ELSE result END,"
                    " client_execution = NULL WHERE key = %s",
                    [(spent(path), key) for key, path in keys],
                )
            for table in (*RUN_TABLES, "ledger_scopes"):
                db.execute(
                    sql.SQL(
                        "DELETE FROM {} WHERE thread_id = %s AND run_id = %s"
                    ).format(sql.Identifier(table)),
                    ids,
                )
            db.execute(
                'DELETE FROM outbox WHERE key COLLATE "C" >= %s AND key COLLATE "C" < %s',
                bounds,
            )
            if run.latest:
                for table in THREAD_TABLES:
                    db.execute(
                        sql.SQL("DELETE FROM {} WHERE thread_id = %s").format(
                            sql.Identifier(table)
                        ),
                        ids[:1],
                    )
            _put_stub(db, _stub(run, [key for key, _ in keys]), last_seq)
        return True


def _stub(run: EndedRun, keys: list[str]) -> RetentionStub:
    return RetentionStub(
        thread_id=run.thread_id,
        run_id=run.run_id,
        tenant_id=run.tenant_id,
        ledger_keys=keys,
        cost_usd=run.cost_usd,
        ended_at=run.ended_at,
    )


def _put_stub(
    db: psycopg.Connection, stub: RetentionStub, last_seq: int | None = None
) -> None:
    db.execute(
        "INSERT INTO retention_stubs (thread_id, run_id, tenant_id, ledger_keys,"
        " cost_usd, ended_at, last_seq) VALUES (%s, %s, %s, %s, %s, %s, %s)"
        " ON CONFLICT DO NOTHING",
        (
            stub.thread_id,
            stub.run_id,
            stub.tenant_id,
            json.dumps(stub.ledger_keys),
            stub.cost_usd,
            stub.ended_at,
            last_seq,
        ),
    )


class PostgresRunRequests(_Store, RunRequests):
    """Version-tagged run requests (S7), one row per run, never rewritten."""

    def put(self, thread_id: str, request: RunRequest) -> None:
        with self._fenced() as db:
            self.insert(db, thread_id, request)

    @staticmethod
    def insert(db: psycopg.Connection, thread_id: str, request: RunRequest) -> None:
        db.execute(
            "INSERT INTO run_requests (thread_id, run_id, request, tenant_id)"
            " VALUES (%s, %s, %s, " + _TENANT + ")",
            (thread_id, request.run_id, request.model_dump_json(), thread_id),
        )

    def worker_error(self, thread_id: str, run_id: str) -> str | None:
        with self._db() as db:
            row = db.execute(
                "SELECT worker_error FROM run_requests WHERE thread_id = %s AND run_id = %s",
                (thread_id, run_id),
            ).fetchone()
        return None if row is None else row[0]

    def worker_errors(
        self, thread_id: str, *, tenant_id: str
    ) -> dict[str, tuple[str, str]]:
        with self._db() as db:
            rows = db.execute(
                "SELECT request, worker_error FROM run_requests WHERE thread_id = %s"
                " AND tenant_id = %s AND worker_error IS NOT NULL",
                (thread_id, tenant_id),
            ).fetchall()
        failed = {}
        for raw, error in rows:
            request = RunRequest.model_validate_json(raw)
            failed[request.run_id] = request.agent, error
        return failed

    def get(self, thread_id: str, run_id: str) -> RunRequest | None:
        with self._db() as db:
            row = db.execute(
                "SELECT request FROM run_requests WHERE thread_id = %s AND run_id = %s",
                (thread_id, run_id),
            ).fetchone()
        return None if row is None else RunRequest.model_validate_json(row[0])


class WorkerSession:
    """A live worker holds a shared advisory lock on its version's presence key."""

    def __init__(self, db: psycopg.Connection, code_version: str):
        self.db, self.code_version = db, code_version
        self.lock = Lock()
        self.gate = _lock_key(db, "worker routing", code_version)
        self.presence = _lock_key(db, "worker presence", code_version)
        with self.db.transaction():
            self._lock_gate()
            self.db.execute("SELECT pg_advisory_lock_shared(%s)", (self.presence,))
        self.registered = True

    def _lock_gate(self) -> None:
        self.db.execute("SELECT pg_advisory_xact_lock(%s)", (self.gate,))

    def check(self) -> None:
        """A lost presence session must be replaced before the next claim."""
        with self.lock:
            if self.registered:
                self.db.execute("SELECT 1")

    def stop_if_idle(self) -> bool:
        with self.lock, self.db.transaction():
            self._lock_gate()
            pending = self.db.execute(
                "SELECT 1 FROM run_leases WHERE code_version = %s"
                " AND (queued OR token IS NOT NULL) LIMIT 1",
                (self.code_version,),
            ).fetchone()
            if pending is not None:
                return False
            self._unregister()
            return True

    def close(self) -> None:
        with self.lock:
            if self.registered and not self.db.closed:
                with self.db.transaction():
                    self._lock_gate()
                    self._unregister()

    def _unregister(self) -> None:
        self.db.execute("SELECT pg_advisory_unlock_shared(%s)", (self.presence,))
        self.registered = False


class PostgresLeaseStore(_Store, LeaseStore):
    """The lease table (S7, ADR 0086, ADR 0106): one row per thread, naming the
    run to run next and its code version. `queued`: waiting for a claim. A held
    lease has a `worker`, a `token` and an `expires_at` by `clock`; a released
    one has none of them, so a paused run's row waits until `enqueue` queues it
    again.

    `claim` takes a queued row, or an expired lease, with `FOR UPDATE SKIP
    LOCKED`, and bumps the thread's fence token (`thread_fences`, C6) in the same
    transaction: the lease's token is the fence token, so a takeover makes every
    write under the old lease raise `StaleFence`. `renew` and `release` match the
    lease's token, so a stale holder changes no row: its renew raises
    `StaleFence`, its release does nothing.
    """

    def __init__(
        self,
        url: str,
        *,
        pool: ConnectionPool | None = None,
        clock: Clock = time.time,
    ):
        super().__init__(url, pool=pool)
        self.clock = clock

    @contextmanager
    def admission(
        self, thread_id: str
    ) -> Generator[Callable[[RunRequest, StartKey | None], None]]:
        """Exclude other admissions, direct starts and claims across the checkpoint read."""
        with _connection(self.url, None) as db:
            lock = _lock_key(db, "thread", thread_id)
            if not _locked(db, lock):
                raise ThreadBusy(f"Thread {thread_id!r} is running elsewhere")
            try:
                if db.execute(
                    "SELECT 1 FROM run_leases WHERE thread_id = %s"
                    " AND (queued OR token IS NOT NULL)",
                    (thread_id,),
                ).fetchone():
                    raise ThreadBusy(f"Thread {thread_id!r} is queued or leased")
                yield lambda request, key: self._admit(db, thread_id, request, key)
            finally:
                _unlock(db, lock)

    def _admit(
        self,
        db: psycopg.Connection,
        thread_id: str,
        request: RunRequest,
        key: StartKey | None,
    ) -> None:
        with db.transaction():
            self._lock_routing(db, request.code_version)
            if key is not None:
                settled = db.execute(
                    "UPDATE start_keys SET run_id = %s WHERE tenant_id = %s"
                    " AND key = %s AND thread_id = %s AND claimed_at = %s AND run_id IS NULL",
                    (request.run_id, key.tenant_id, key.key, thread_id, key.claimed_at),
                ).rowcount
                if not settled:
                    raise RuntimeError("The start key claim changed before admission")
            PostgresRunRequests.insert(db, thread_id, request)
            self._enqueue(db, thread_id, request.run_id, request.code_version)

    def active(self, thread_id: str, *, tenant_id: str) -> tuple[str, str, str] | None:
        """The admitted run (id, agent, status), even before an outbox event."""
        with self._db() as db:
            row = db.execute(
                "SELECT r.request, l.queued FROM run_leases l JOIN run_requests r"
                " ON r.thread_id = l.thread_id AND r.run_id = l.run_id"
                " WHERE l.thread_id = %s AND l.tenant_id = %s"
                " AND (l.queued OR l.token IS NOT NULL)",
                (thread_id, tenant_id),
            ).fetchone()
        if row is None:
            return None
        request = RunRequest.model_validate_json(row[0])
        return request.run_id, request.agent, "queued" if row[1] else "running"

    def enqueue(self, thread_id: str, run_id: str, *, code_version: str) -> None:
        """A held lease stays held: its row is claimed again once released.
        Another run of the thread queued or held is never replaced: RuntimeError."""
        with self._db() as db, db.transaction():
            self._lock_routing(db, code_version)
            row = db.execute(
                "SELECT request FROM run_requests WHERE thread_id = %s AND run_id = %s",
                (thread_id, run_id),
            ).fetchone()
            if (
                row is not None
                and RunRequest.model_validate_json(row[0]).code_version != code_version
            ):
                raise RuntimeError(
                    f"Run {run_id!r} is stamped with a different code version"
                )
            self._enqueue(db, thread_id, run_id, code_version)

    @contextmanager
    def worker_session(self, code_version: str) -> Generator[WorkerSession]:
        # A dedicated session keeps presence tied to this worker's lifetime.
        with _connection(self.url, None) as db:
            session = WorkerSession(db, code_version)
            try:
                yield session
            finally:
                session.close()

    @staticmethod
    def _lock_routing(db: psycopg.Connection, code_version: str) -> None:
        gate = _lock_key(db, "worker routing", code_version)
        db.execute("SELECT pg_advisory_xact_lock(%s)", (gate,))

    def answer(
        self,
        thread_id: str,
        request: RunRequest,
        given: Mapping[str, object],
        now: float,
        *,
        after: int | None = None,
    ) -> bool:
        """Check for a matching worker, save answers and queue as one transaction."""
        code_version = request.code_version
        with self._db() as db, fenced_transaction(db):
            self._lock_routing(db, code_version)
            key = _lock_key(db, "worker presence", code_version)
            if _fetched(db.execute("SELECT pg_try_advisory_xact_lock(%s)", (key,))):
                return False  # the exclusive lock fit: no worker holds a shared one
            self._enqueue(db, thread_id, request.run_id, code_version, resuming=True)
            if db.execute(
                "SELECT 1 FROM run_requests WHERE thread_id = %s AND run_id = %s"
                " AND worker_error IS NOT NULL",
                (thread_id, request.run_id),
            ).fetchone():
                raise RuntimeError(f"Run {request.run_id!r} exhausted worker recovery")
            if (
                after is not None
                and db.execute(
                    'SELECT 1 FROM outbox WHERE key COLLATE "C" >= %s'
                    ' AND key COLLATE "C" < %s AND seq > %s LIMIT 1',
                    (
                        thread_prefix(thread_id),
                        prefix_end(thread_prefix(thread_id)),
                        after,
                    ),
                ).fetchone()
            ):
                raise PauseChanged(f"the pause on thread {thread_id!r} has changed")
            # The worker prunes closed responses against its current checkpoint.
            with db.cursor() as cursor:
                _save_answers(cursor, thread_id, given, now)
            return True

    @staticmethod
    def _enqueue(
        db: psycopg.Connection,
        thread_id: str,
        run_id: str,
        code_version: str,
        *,
        resuming: bool = False,
    ) -> None:
        queued = db.execute(
            "INSERT INTO run_leases (thread_id, run_id, code_version, queued,"
            " tenant_id) VALUES (%s, %s, %s, TRUE, " + _TENANT + ")"
            " ON CONFLICT (thread_id) DO UPDATE SET"
            " run_id = excluded.run_id, code_version = excluded.code_version,"
            " queued = TRUE,"
            " failures = CASE WHEN run_leases.run_id = excluded.run_id"
            " THEN run_leases.failures ELSE 0 END,"
            " retry_at = CASE WHEN run_leases.run_id = excluded.run_id"
            " THEN run_leases.retry_at ELSE NULL END"
            " WHERE (run_leases.run_id = excluded.run_id"
            " AND run_leases.code_version = excluded.code_version)"
            " OR (NOT %s AND run_leases.run_id <> excluded.run_id"
            " AND NOT run_leases.queued AND run_leases.token IS NULL)",
            (thread_id, run_id, code_version, thread_id, resuming),
        ).rowcount
        if not queued:
            row = db.execute(
                "SELECT run_id, code_version FROM run_leases WHERE thread_id = %s",
                (thread_id,),
            ).fetchone()
            raise RuntimeError(
                f"Thread {thread_id!r} already has lease row {row!r};"
                f" cannot queue run {run_id!r} for code {code_version!r}"
            )

    def claim(self, worker: str, *, code_version: str, ttl_s: float) -> Lease | None:
        now = self.clock()
        with self._db() as db, db.transaction():
            row = db.execute(
                "SELECT thread_id, run_id FROM run_leases WHERE code_version = %s"
                " AND ((token IS NULL AND queued AND (retry_at IS NULL OR retry_at <= %s))"
                " OR expires_at <= %s) LIMIT 1 FOR UPDATE SKIP LOCKED",
                (code_version, now, now),
            ).fetchone()
            if row is None:
                return None
            thread_id, run_id = row
            if not _fetched(
                db.execute(
                    "SELECT pg_try_advisory_xact_lock(%s)",
                    (_lock_key(db, "thread", thread_id),),
                )
            ):
                return None
            bumped = db.execute(_BUMP, (thread_id,)).fetchone()
            assert bumped is not None  # an upsert always returns its row
            lease = Lease(
                thread_id=thread_id,
                run_id=run_id,
                worker=worker,
                token=bumped[0],
                expires_at=now + ttl_s,
            )
            db.execute(
                "UPDATE run_leases SET queued = FALSE, worker = %s, token = %s,"
                " expires_at = %s WHERE thread_id = %s",
                (worker, lease.token, lease.expires_at, thread_id),
            )
        return lease

    def renew(self, lease: Lease, *, ttl_s: float) -> Lease:
        """Raises StaleFence once another worker, or a direct start, took the
        thread; a lease that expired with nobody taking it renews."""
        expires_at = self.clock() + ttl_s
        with self._db() as db:
            renewed = db.execute(
                "UPDATE run_leases SET expires_at = %s WHERE thread_id = %s"
                " AND token = %s AND token = (SELECT token FROM thread_fences"
                " WHERE thread_fences.thread_id = run_leases.thread_id)",
                (expires_at, lease.thread_id, lease.token),
            ).rowcount
        if not renewed:
            raise StaleFence(
                f"Thread {lease.thread_id!r} was taken over: lease token"
                f" {lease.token} is no longer the thread's"
            )
        return lease.model_copy(update={"expires_at": expires_at})

    def retry(self, lease: Lease, *, max_attempts: int) -> None:
        """Release and schedule a failed invocation, or persist a terminal error."""
        with self._db() as db, db.transaction():
            row = db.execute(
                "SELECT failures FROM run_leases WHERE thread_id = %s AND token = %s"
                " FOR UPDATE",
                (lease.thread_id, lease.token),
            ).fetchone()
            if row is None:
                return
            # Take locks in claim order: lease first, then current fence.
            with fenced(Fence(thread_id=lease.thread_id, token=lease.token)):
                _check_fence(db)
            failures = row[0] + 1
            retry = failures < max_attempts
            if not retry:
                db.execute(
                    "UPDATE run_requests SET worker_error = %s WHERE thread_id = %s"
                    " AND run_id = %s",
                    (
                        f"Worker recovery failed after {max_attempts} attempts",
                        lease.thread_id,
                        lease.run_id,
                    ),
                )
                db.execute(
                    "UPDATE inbox_runs SET phase = 'closed' WHERE thread_id = %s AND run_id = %s",
                    (lease.thread_id, lease.run_id),
                )
            db.execute(
                "UPDATE run_leases SET failures = %s, retry_at = %s, queued = %s,"
                " worker = NULL, token = NULL, expires_at = NULL WHERE thread_id = %s",
                (
                    failures,
                    self.clock() + 2 ** (failures - 1) if retry else None,
                    retry,
                    lease.thread_id,
                ),
            )

    def release(self, lease: Lease) -> None:
        with self._db() as db:
            db.execute(
                "UPDATE run_leases SET worker = NULL, token = NULL, expires_at = NULL,"
                " failures = 0, retry_at = NULL WHERE thread_id = %s AND token = %s",
                (lease.thread_id, lease.token),
            )
