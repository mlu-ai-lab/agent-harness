import fcntl
import hashlib
import json
import os
import sqlite3
import time
from collections.abc import Generator, Mapping, Sequence
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Literal

from pydantic import JsonValue

from contract.approvals import ApprovalStore, SavedChoice
from contract.attempts import AttemptStore
from contract.audit import AuditLine, AuditLog
from contract.feedback import Feedback, FeedbackStore
from contract.fence import Fence, ThreadBusy, ThreadLock, check, in_force
from contract.files import RunFile, RunFiles, check_window, file_path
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
from contract.ledger import LedgerEntry, LedgerIndex, LedgerRecord, LedgerStore
from contract.migrations import Migration, migrate, version
from contract.outbox import (
    OutboxStore,
    StoredEvent,
    ThreadEvents,
    key_thread,
    stored_event,
    thread_prefix,
)
from contract.pinning import PinStore
from contract.recording import (
    RecordedDecision,
    RecordedRun,
    Recording,
    RecordingStore,
    RunRecords,
)
from contract.records import EffectRecord
from contract.retention import (
    RUN_TABLES,
    THREAD_TABLES,
    EndedRun,
    RetentionStore,
    RetentionStub,
    RunContents,
    ended_run,
    latest_runs,
    run_prefix,
    spent,
)
from contract.rows import (
    START_KEY_COLUMNS,
    answer_rows,
    api_key,
    approval_answer,
    approval_row,
    audit_line,
    audit_row,
    feedback_entry,
    feedback_row,
    fork_source,
    json_text,
    ledger_entry,
    ledger_records,
    recorded_decision,
    recorded_run,
    recording,
    scope_key,
    stamp_path,
    stamped,
    start_key,
    still_open,
    timeline_fact,
)
from contract.runs import (
    AnswerStore,
    CallMarks,
    RunRequest,
    RunRequests,
    SegmentStore,
    Stamped,
    StampLog,
)
from contract.sandbox import SandboxIndex, SandboxLog
from contract.spend import SpendEntry, SpendStore, Spent, spend_tenant
from contract.start_keys import StartKey, StartKeys
from contract.tenancy import APIKey, APIKeyRows, ThreadOwners
from contract.timeline import Fact, Kind, Timeline
from contract.tokens import MCPTokenRows, TokenKind
from kernel.brain import Pins
from kernel.control import Boundary
from kernel.effects import AgentResult, Decision, EffectResult
from kernel.ids import RunScope
from kernel.observer import EffectContext
from kernel.spend import SpendCall
from kernel.version import VersionStamp

# A row's tenant (S3): its thread owner's, looked up in the row's own INSERT
# from the thread id given as the statement's last parameter; NULL when nobody
# owns the thread. A ledger row finds its thread through its `ledger_scopes` row,
# which the ledger records before it starts the key.
TENANT = "(SELECT tenant_id FROM threads WHERE thread_id = ?)"
LEDGER_TENANT = (
    "(SELECT t.tenant_id FROM ledger_scopes s JOIN threads t"
    " ON t.thread_id = s.thread_id WHERE s.key = ?)"
)

# The token of each thread's latest acquire (C6): the one every write checks.
FENCES = (
    "CREATE TABLE IF NOT EXISTS thread_fences (thread_id TEXT PRIMARY KEY,"
    " token INTEGER NOT NULL)"
)


# S3 (#176, ADR 0105): the tables auth and tenancy add, then a `tenant_id` on
# every table a run writes (`TENANT`). The same list, in the same order, on Postgres.
TENANT_TABLES = (
    "approvals",
    "pins",
    "outbox",
    "ledger",
    "ledger_scopes",
    "recordings",
    "recorded_runs",
    "recorded_asks",
    "attempts",
    "model_call_marks",
    "langgraph_runs",
    "langgraph_stamps",
    "langgraph_segments",
    "langgraph_answers",
    "run_files",
    "sandbox_log",
    "sandboxes",
)
TENANCY = (
    "CREATE TABLE IF NOT EXISTS threads (thread_id TEXT PRIMARY KEY,"
    " tenant_id TEXT NOT NULL, user_id TEXT NOT NULL, created_at REAL NOT NULL)",
    "CREATE TABLE IF NOT EXISTS api_keys (key_id TEXT PRIMARY KEY,"
    " digest TEXT NOT NULL UNIQUE, user_id TEXT NOT NULL, tenant_id TEXT NOT NULL,"
    " created_at REAL NOT NULL, revoked_at REAL)",
    "CREATE TABLE IF NOT EXISTS audit (seq INTEGER PRIMARY KEY AUTOINCREMENT,"
    " at REAL NOT NULL, who TEXT, tenant_id TEXT, action TEXT NOT NULL,"
    " thread_id TEXT, run_id TEXT, outcome TEXT NOT NULL, detail TEXT NOT NULL)",
    "CREATE INDEX IF NOT EXISTS audit_tenant ON audit (tenant_id, seq)",
    *(f"ALTER TABLE {table} ADD COLUMN tenant_id TEXT" for table in TENANT_TABLES),
)

# S8 (#51, ADR 0122): the run timeline the inspector reads, and each fork's source.
INSPECTION = (
    "CREATE TABLE IF NOT EXISTS timeline (seq INTEGER PRIMARY KEY,"
    " thread_id TEXT NOT NULL, run_id TEXT NOT NULL, path TEXT NOT NULL,"
    " kind TEXT NOT NULL, fact TEXT NOT NULL, tenant_id TEXT,"
    " UNIQUE (thread_id, run_id, path, kind))",
    "CREATE TABLE IF NOT EXISTS forks (run_id TEXT PRIMARY KEY,"
    " thread_id TEXT NOT NULL, source_thread TEXT NOT NULL,"
    " source_run TEXT NOT NULL, from_step INTEGER NOT NULL, tenant_id TEXT)",
)


class _Store:
    """One SQLite file shared by every store: opening any store migrates the file
    to every store's latest schema (`migrations`, #92).

    Each operation opens its own short-lived connection (ADR 0009). Each write,
    and the ledger read that decides a send, is one transaction that checks the
    fence in force first (`_fenced`).
    """

    # The store's tables as they stood when migrations began: part of the first
    # changes, never edited. A later table or column is a new change (`_LATER`).
    SCHEMA: tuple[str, ...] = ()

    def __init__(self, path: Path):
        self.path = path
        with self._db() as db:
            migrate(db, migrations())

    @contextmanager
    def _db(self) -> Generator[sqlite3.Connection]:
        with closing(connect(self.path)) as db:
            yield db

    @contextmanager
    def _fenced(self) -> Generator[sqlite3.Connection]:
        with self._db() as db, fenced_transaction(db):
            yield db


@contextmanager
def fenced_transaction(db: sqlite3.Connection) -> Generator[None]:
    """The block as one write transaction (`BEGIN IMMEDIATE`) that first checks
    the fence in force, if any, against its thread's token (C6).

    SQLite has one writer at a time and `acquire` bumps the token in a write
    of its own, so no acquire lands between the check and the commit. Anything
    raised, `StaleFence` included, rolls the whole block back.
    """
    db.execute("BEGIN IMMEDIATE")
    try:
        fence = in_force()
        if fence is not None:
            row = db.execute(
                "SELECT token FROM thread_fences WHERE thread_id = ?",
                (fence.thread_id,),
            ).fetchone()
            check(fence, None if row is None else row[0])
        yield
        db.execute("COMMIT")
    except BaseException:
        if db.in_transaction:  # a failed COMMIT may have rolled back already
            db.execute("ROLLBACK")
        raise


def connect(path: Path) -> sqlite3.Connection:
    Path(path).parent.mkdir(parents=True, exist_ok=True)  # a new home or thread folder
    db = sqlite3.connect(path, timeout=30, isolation_level=None)
    db.execute("PRAGMA busy_timeout=30000")
    deadline = time.monotonic() + 30
    while True:
        try:
            db.execute("PRAGMA journal_mode=WAL")
            return db
        except sqlite3.OperationalError as error:
            # Two first opens of a new file can both hold the read lock while each
            # wants the write lock to switch to WAL; SQLite then returns BUSY at once
            # instead of waiting (its deadlock rule), so rerun it once ours is dropped.
            if error.sqlite_errorcode != sqlite3.SQLITE_BUSY or (
                time.monotonic() > deadline
            ):
                db.close()
                raise
            time.sleep(0.01)


class SQLiteApprovalStore(_Store, ApprovalStore):
    """One answer per run scope, a decision or a question's saved choice (F9); the
    first one recorded is kept and never rewritten.

    The scope is the whole key, so a decision from another thread, run or effect
    path is never found; `args_hash` is kept so a reader can check the arguments.
    """

    SCHEMA = (
        "CREATE TABLE IF NOT EXISTS approvals (thread_id TEXT NOT NULL,"
        " run_id TEXT NOT NULL, path TEXT NOT NULL,"
        " args_hash TEXT NOT NULL,"
        " approved INTEGER NOT NULL CHECK (approved IN (0, 1)),"
        " approver TEXT NOT NULL, message TEXT,"
        " PRIMARY KEY (thread_id, run_id, path))",
    )

    def get(self, scope: RunScope) -> Decision | SavedChoice | None:
        with self._db() as db:
            row = db.execute(
                "SELECT args_hash, approved, approver, message, choice FROM approvals"
                " WHERE thread_id=? AND run_id=? AND path=?",
                scope_key(scope),
            ).fetchone()
        return None if row is None else approval_answer(row)

    def put(self, scope: RunScope, decision: Decision | SavedChoice) -> None:
        args_hash, approved, approver, message, choice = approval_row(decision)
        with self._fenced() as db:
            db.execute(
                "INSERT OR IGNORE INTO approvals (thread_id, run_id, path, args_hash,"
                " approved, approver, message, choice, tenant_id)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, " + TENANT + ")",
                (
                    *scope_key(scope),
                    args_hash,
                    int(approved),
                    approver,
                    message,
                    choice,
                    scope.thread_id,
                ),
            )


class SQLitePinStore(_Store, PinStore):
    """Pins by run scope; the first pin written for a scope is kept."""

    SCHEMA = (
        "CREATE TABLE IF NOT EXISTS pins (thread_id TEXT, run_id TEXT, path TEXT,"
        " pins TEXT NOT NULL, PRIMARY KEY (thread_id, run_id, path))",
    )

    def get(self, scope: RunScope) -> Pins | None:
        with self._db() as db:
            row = db.execute(
                "SELECT pins FROM pins WHERE thread_id=? AND run_id=? AND path=?",
                scope_key(scope),
            ).fetchone()
        return None if row is None else Pins.model_validate_json(row[0])

    def put(self, scope: RunScope, pins: Pins) -> None:
        with self._fenced() as db:
            db.execute(
                "INSERT OR IGNORE INTO pins (thread_id, run_id, path, pins, tenant_id)"
                " VALUES (?, ?, ?, ?, " + TENANT + ")",
                (*scope_key(scope), pins.model_dump_json(), scope.thread_id),
            )


# The outbox without AUTOINCREMENT (#51, ADR 0122), one statement per change: a
# kill between two is finished by the next open, which migrates before any use.
OUTBOX_NUMBERING = (
    "ALTER TABLE outbox RENAME TO outbox_autoincrement",
    "CREATE TABLE outbox (seq INTEGER PRIMARY KEY, key TEXT NOT NULL UNIQUE,"
    " event TEXT NOT NULL, tenant_id TEXT)",
    # An outbox from before tenancy has no tenant column: the join gives a NULL one.
    "INSERT INTO outbox (seq, key, event, tenant_id)"
    " SELECT seq, key, event, tenant_id FROM outbox_autoincrement"
    " NATURAL LEFT JOIN (SELECT NULL AS tenant_id)",
    "CREATE TABLE IF NOT EXISTS outbox_floor (seq INTEGER PRIMARY KEY, tenant_id TEXT)",
    "INSERT OR IGNORE INTO outbox_floor (seq) SELECT seq FROM sqlite_sequence"
    " WHERE name = 'outbox_autoincrement'",
    "DROP TABLE outbox_autoincrement",
)


class SQLiteOutboxStore(_Store, OutboxStore, ThreadEvents):
    """`outbox(seq, key, event)`: one row per key, numbered densely in commit order.

    `append` looks the key up and inserts it in one write transaction, taking
    the next number after the highest live row, the `outbox_floor` (the counter
    AUTOINCREMENT kept before #51), and the highest retention stub number.
    A number is never reused and no other row changes:
    appending to one thread leaves every other thread's rows as they were
    (ADR 0122). SQLite has one writer at a time, so numbers commit in order and
    a reader never sees n + 1 before n.
    """

    SCHEMA = (
        "CREATE TABLE IF NOT EXISTS outbox"
        " (seq INTEGER PRIMARY KEY AUTOINCREMENT,"
        " key TEXT NOT NULL UNIQUE, event TEXT NOT NULL)",
    )

    def append(self, key: str, event: dict[str, JsonValue]) -> int:
        encoded = json.dumps(
            event, separators=(",", ":"), ensure_ascii=False, allow_nan=False
        )
        with self._fenced() as db:
            row = db.execute("SELECT seq FROM outbox WHERE key=?", (key,)).fetchone()
            if row is None:
                row = db.execute(
                    "INSERT INTO outbox (seq, key, event, at, tenant_id) VALUES (1 + max("
                    "coalesce((SELECT max(seq) FROM outbox), 0),"
                    " coalesce((SELECT max(seq) FROM outbox_floor), 0),"
                    " coalesce((SELECT max(last_seq) FROM retention_stubs), 0)),"
                    " ?, ?, ?, " + TENANT + ") RETURNING seq",
                    (key, encoded, time.time(), key_thread(key)),
                ).fetchone()
        return row[0]

    def read(self, after: int = 0) -> list[dict[str, JsonValue]]:
        with self._db() as db:
            rows = db.execute(
                "SELECT event FROM outbox WHERE seq > ? ORDER BY seq", (after,)
            ).fetchall()
        return [json.loads(event) for (event,) in rows]

    def thread(
        self, thread_id: str, after: int = 0, *, tenant_id: str | None = None
    ) -> list[StoredEvent]:
        """By the stored key's prefix, compared exactly (no LIKE wildcards)."""
        prefix = thread_prefix(thread_id)
        with self._db() as db:
            rows = db.execute(
                "SELECT seq, key, event FROM outbox"
                " WHERE seq > ? AND substr(key, 1, ?) = ?"
                " AND (? IS NULL OR tenant_id = ?) ORDER BY seq",
                (after, len(prefix), prefix, tenant_id, tenant_id),
            ).fetchall()
        return [stored_event(*row) for row in rows]


class SQLiteLedgerStore(_Store, LedgerStore, LedgerIndex):
    """One row per idempotency key; `result` is the EffectResult JSON once done.

    `ledger_scopes` remembers the run scope and tool behind each key, so `under`
    can list a run's entries by path prefix; the key itself stays the C1 hash.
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
        (C6, ADR 0060). With no fence in force it is a plain read, which takes
        no write lock."""
        with self._fenced() if in_force() else self._db() as db:
            row = db.execute(
                "SELECT status, result FROM ledger WHERE key=?", (key,)
            ).fetchone()
        return None if row is None else ledger_entry(*row)

    def start(self, key: str) -> None:
        with self._fenced() as db:
            try:
                db.execute(
                    "INSERT INTO ledger (key, status, result, tenant_id)"
                    " VALUES (?, 'started', NULL, " + LEDGER_TENANT + ")",
                    (key, key),
                )
            except sqlite3.IntegrityError:
                raise KeyError(key) from None

    def finish(self, key: str, result: EffectResult) -> None:
        with self._fenced() as db:
            db.execute(
                "UPDATE ledger SET status='done', result=? WHERE key=? AND status='started'",
                (result.model_dump_json(exclude={"status"}), key),
            )

    def clear(self, key: str) -> None:
        with self._fenced() as db:
            db.execute("DELETE FROM ledger WHERE key=? AND status='started'", (key,))

    def record(self, key: str, scope: RunScope, tool: str) -> None:
        with self._fenced() as db:
            db.execute(
                "INSERT OR IGNORE INTO ledger_scopes (key, thread_id, run_id, path,"
                " tool, tenant_id) VALUES (?, ?, ?, ?, ?, " + TENANT + ")",
                (key, *scope_key(scope), tool, scope.thread_id),
            )

    def under(self, scope: RunScope) -> list[LedgerRecord]:
        with self._db() as db:
            rows = db.execute(
                "SELECT s.path, s.tool, l.status, l.result FROM ledger_scopes s"
                " JOIN ledger l ON l.key = s.key WHERE s.thread_id=? AND s.run_id=?",
                (scope.thread_id, scope.run_id),
            ).fetchall()
        return ledger_records(rows, scope)


class SQLiteRecordingStore(_Store, RecordingStore, RunRecords):
    """Recordings in the shared database file, one row per (thread, run, path, attempt).

    Every write is `INSERT OR IGNORE`, so the first row for a key is kept: a step
    that re-runs its body under the same attempt records nothing new. A run's
    start and the decisions that settled its questions sit beside them (ADR 0039).
    """

    SCHEMA = (
        "CREATE TABLE IF NOT EXISTS recordings (thread_id TEXT NOT NULL,"
        " run_id TEXT NOT NULL, path TEXT NOT NULL, attempt INTEGER NOT NULL,"
        " kind TEXT NOT NULL CHECK (kind IN ('model', 'tool')),"
        " request_hash TEXT NOT NULL, result TEXT NOT NULL,"
        " PRIMARY KEY (thread_id, run_id, path, attempt))",
        "CREATE INDEX IF NOT EXISTS recordings_run ON recordings (run_id)",
        "CREATE TABLE IF NOT EXISTS recorded_runs (run_id TEXT PRIMARY KEY,"
        " thread_id TEXT NOT NULL, agent TEXT NOT NULL, task TEXT NOT NULL,"
        " max_cost_usd REAL)",
        "CREATE TABLE IF NOT EXISTS recorded_asks (thread_id TEXT NOT NULL,"
        " run_id TEXT NOT NULL, path TEXT NOT NULL, approval_id TEXT NOT NULL,"
        " args_hash TEXT NOT NULL, decision TEXT,"
        " PRIMARY KEY (thread_id, run_id, path, approval_id))",
    )

    def keep_boundary(self, scope: RunScope, boundary: Boundary) -> None:
        with self._fenced() as db:
            record_boundary(db.execute, scope, boundary.model_dump_json())

    def boundaries(self, thread_id: str, run_id: str):
        with self._db() as db:
            query = db.execute
            return read_boundaries(query, thread_id, run_id)

    def put(self, recording: Recording) -> None:
        ctx = EffectContext(
            thread_id=recording.thread_id,
            run_id=recording.run_id,
            path=recording.path,
            attempt=recording.attempt,
        )
        self._put(ctx, None, recording)

    def put_effect(
        self, ctx: EffectContext, effect: EffectRecord, recording: Recording | None
    ) -> None:
        self._put(ctx, effect, recording)

    def _put(
        self,
        ctx: EffectContext,
        effect: EffectRecord | None,
        recording: Recording | None,
    ) -> None:
        # The legacy discriminator is used only by replay. E1-only rows
        # carry their actual kind in the effect and never enter the replay view.
        kind = recording.kind if recording is not None else "tool"
        scope = RunScope(thread_id=ctx.thread_id, run_id=ctx.run_id, path=ctx.path)
        with self._fenced() as db:
            db.execute(
                "INSERT OR IGNORE INTO recordings (thread_id, run_id, path, attempt,"
                " kind, request_hash, result, effect, replayable, tenant_id)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, " + TENANT + ")",
                (
                    *scope_key(scope),
                    ctx.attempt,
                    kind,
                    "" if recording is None else recording.request_hash,
                    json_text(None if recording is None else recording.result),
                    None if effect is None else effect.model_dump_json(),
                    recording is not None,
                    ctx.thread_id,
                ),
            )

    def run(self, run_id: str) -> list[Recording]:
        with self._db() as db:
            rows = db.execute(
                "SELECT thread_id, path, attempt, kind, request_hash, result"
                " FROM recordings WHERE run_id=? AND replayable"
                " ORDER BY thread_id, path, attempt",
                (run_id,),
            ).fetchall()
        return [recording(run_id, row) for row in rows]

    def effects(self, run_id: str) -> list[EffectRecord]:
        with self._db() as db:
            rows = db.execute(
                "SELECT effect FROM recordings WHERE run_id=? AND effect IS NOT NULL"
                " ORDER BY path, attempt",
                (run_id,),
            ).fetchall()
        return [EffectRecord.model_validate_json(row[0]) for row in rows]

    def begin(self, run: RecordedRun) -> None:
        with self._fenced() as db:
            db.execute(
                "INSERT OR IGNORE INTO recorded_runs (run_id, thread_id, agent, task,"
                " max_cost_usd, context, previous, redact, tenant_id)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, " + TENANT + ")",
                (
                    run.run_id,
                    run.thread_id,
                    run.agent,
                    run.task,
                    run.max_cost_usd,
                    run.context.model_dump_json(),
                    None if run.previous is None else json_text(run.previous),
                    run.redact,
                    run.thread_id,
                ),
            )

    def started(self, run_id: str) -> RecordedRun | None:
        with self._db() as db:
            row = db.execute(
                "SELECT thread_id, agent, task, max_cost_usd, context, previous, trace_id, finished, redact"
                " FROM recorded_runs WHERE run_id=?",
                (run_id,),
            ).fetchone()
        return None if row is None else recorded_run(run_id, row)

    def trace(self, run_id: str, trace_id: str) -> None:
        with self._fenced() as db:
            db.execute(
                "UPDATE recorded_runs SET trace_id=? WHERE run_id=? AND trace_id IS NULL",
                (trace_id, run_id),
            )

    def finish(self, run_id: str, result: AgentResult) -> bool:
        with self._fenced() as db:
            return (
                db.execute(
                    "UPDATE recorded_runs SET finished=? WHERE run_id=? AND finished IS NULL",
                    (result.model_dump_json(), run_id),
                ).rowcount
                == 1
            )

    def decide(self, decided: RecordedDecision) -> None:
        scope = RunScope(
            thread_id=decided.thread_id, run_id=decided.run_id, path=decided.path
        )
        decision = decided.decision
        with self._fenced() as db:
            db.execute(
                "INSERT OR IGNORE INTO recorded_asks (thread_id, run_id, path,"
                " approval_id, args_hash, decision, stale, tenant_id)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, " + TENANT + ")",
                (
                    *scope_key(scope),
                    decided.approval_id,
                    decided.args_hash,
                    None if decision is None else decision.model_dump_json(),
                    decided.stale,
                    decided.thread_id,
                ),
            )

    def decisions(self, run_id: str) -> list[RecordedDecision]:
        """In the order they were recorded."""
        with self._db() as db:
            rows = db.execute(
                "SELECT thread_id, path, approval_id, args_hash, decision, stale"
                " FROM recorded_asks WHERE run_id=? ORDER BY rowid",
                (run_id,),
            ).fetchall()
        return [recorded_decision(run_id, row) for row in rows]


class SQLiteAttemptStore(_Store, AttemptStore):
    """A counter per run scope, bumped atomically as each durable step's first action."""

    SCHEMA = (
        "CREATE TABLE IF NOT EXISTS attempts (thread_id TEXT, run_id TEXT, path TEXT,"
        " attempt INTEGER NOT NULL, PRIMARY KEY (thread_id, run_id, path))",
    )

    def increment(self, scope: RunScope) -> int:
        with self._fenced() as db:
            row = db.execute(
                "INSERT INTO attempts (thread_id, run_id, path, attempt, tenant_id)"
                " VALUES (?, ?, ?, 1, " + TENANT + ") ON CONFLICT DO UPDATE"
                " SET attempt = attempt + 1 RETURNING attempt",
                (*scope_key(scope), scope.thread_id),
            ).fetchone()
        return row[0]


class SQLiteCallMarks(_Store, CallMarks):
    """A count per model step's run scope, bumped as the call's last act before it
    starts (ADR 0062); the host's own table, apart from the attempt counter."""

    SCHEMA = (
        "CREATE TABLE IF NOT EXISTS model_call_marks (thread_id TEXT, run_id TEXT,"
        " path TEXT, calls INTEGER NOT NULL, PRIMARY KEY (thread_id, run_id, path))",
    )

    def count(self, scope: RunScope) -> int:
        with self._db() as db:
            row = db.execute(
                "SELECT calls FROM model_call_marks WHERE thread_id = ?"
                " AND run_id = ? AND path = ?",
                scope_key(scope),
            ).fetchone()
        return 0 if row is None else row[0]

    def mark(self, scope: RunScope) -> int:
        with self._fenced() as db:
            row = db.execute(
                "INSERT INTO model_call_marks (thread_id, run_id, path, calls,"
                " tenant_id) VALUES (?, ?, ?, 1, " + TENANT + ") ON CONFLICT DO UPDATE"
                " SET calls = calls + 1 RETURNING calls",
                (*scope_key(scope), scope.thread_id),
            ).fetchone()
        return row[0]

    def spend_calls(
        self, scope: RunScope, calls: list[SpendCall] | None
    ) -> list[SpendCall]:
        with self._fenced() as db:
            if calls is None:
                row = db.execute(
                    "SELECT spend_calls FROM model_call_marks"
                    " WHERE thread_id = ? AND run_id = ? AND path = ?",
                    scope_key(scope),
                ).fetchone()
                return (
                    []
                    if row is None or row[0] is None
                    else [SpendCall.model_validate(item) for item in json.loads(row[0])]
                )
            db.execute(
                "INSERT INTO model_call_marks (thread_id, run_id, path, calls, spend_calls, tenant_id)"
                " VALUES (?, ?, ?, 0, ?, " + TENANT + ")"
                " ON CONFLICT (thread_id, run_id, path) DO UPDATE"
                " SET spend_calls = excluded.spend_calls",
                (
                    *scope_key(scope),
                    json.dumps([call.model_dump(mode="json") for call in calls]),
                    scope.thread_id,
                ),
            )
            return calls


class SQLiteThreadLock(_Store, ThreadLock):
    """ADR 0012's `flock` per thread, plus a token row per thread in the same
    file (C6, ADR 0050).

    `acquire` is called before the thread's state is read and its fence is
    released when `start` or `resume` returns, by which time LangGraph has
    joined every task it started. The OS drops the lock only when its file is
    closed, which happens on release or when the process is gone, never on a
    timeout, so no replay can overlap a process that is slow or stopped but
    alive, and a held fence never goes stale. SQLite needs a local disk, so
    every process that can open the database can see these locks.
    """

    def __init__(self, path: Path):
        super().__init__(path)
        path = Path(path).resolve()  # one lock folder per file
        self.folder = path.with_name(path.name + ".threads")
        self.held: dict[tuple[str, int], int] = {}  # each fence's open lock file

    def acquire(self, thread_id: str) -> Fence:
        self.folder.mkdir(parents=True, exist_ok=True)
        name = hashlib.sha256(thread_id.encode()).hexdigest() + ".lock"
        # Each open is its own lock owner, so a second call in this process conflicts too.
        fd = os.open(self.folder / name, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise ThreadBusy(f"Thread {thread_id!r} is running elsewhere") from None
            with self._db() as db:
                (token,) = db.execute(
                    "INSERT INTO thread_fences VALUES (?, 1) ON CONFLICT (thread_id)"
                    " DO UPDATE SET token = token + 1 RETURNING token",
                    (thread_id,),
                ).fetchone()
        except BaseException:
            os.close(fd)  # releases the lock
            raise
        self.held[(thread_id, token)] = fd
        return Fence(thread_id=thread_id, token=token)

    def release(self, fence: Fence) -> None:
        fd = self.held.pop((fence.thread_id, fence.token), None)
        if fd is not None:
            os.close(fd)  # releases the lock


class SQLiteStampLog(_Store, StampLog):
    """The stamps each thread's latest run recorded, saved by the version steps
    and by an accepted resume (K9, #80).

    The latest run is noted before it is invoked: a run killed before its first
    checkpoint can't be resumed, and the next start notes its own. Also keeps
    the `waiting` paths a clean pause saves.
    """

    SCHEMA = (
        "CREATE TABLE IF NOT EXISTS langgraph_runs (thread_id TEXT PRIMARY KEY,"
        " run_id TEXT NOT NULL, waiting TEXT NOT NULL DEFAULT '[]')",
        "CREATE TABLE IF NOT EXISTS langgraph_stamps (thread_id TEXT NOT NULL,"
        " run_id TEXT NOT NULL, path TEXT NOT NULL, idx INTEGER NOT NULL,"
        " stamp TEXT NOT NULL, PRIMARY KEY (thread_id, run_id, path, idx))",
    )

    def begin(self, thread_id: str, run_id: str) -> None:
        with self._fenced() as db:
            db.execute(
                "INSERT INTO langgraph_runs (thread_id, run_id, waiting, tenant_id)"
                " VALUES (?, ?, '[]', " + TENANT + ") ON CONFLICT (thread_id)"
                " DO UPDATE SET run_id = excluded.run_id, waiting = '[]'",
                (thread_id, run_id, thread_id),
            )

    def paused(self, thread_id: str, waiting: Sequence[tuple[str, ...]]) -> None:
        """The paths of the questions the thread's segment paused on; [] while a
        segment runs, so a kill leaves none."""
        with self._fenced() as db:
            db.execute(
                "UPDATE langgraph_runs SET waiting = ? WHERE thread_id = ?",
                (json.dumps(list(waiting)), thread_id),
            )

    def waiting(self, thread_id: str) -> list[tuple[str, ...]]:
        with self._db() as db:
            row = db.execute(
                "SELECT waiting FROM langgraph_runs WHERE thread_id = ?", (thread_id,)
            ).fetchone()
        return [] if row is None else [tuple(path) for path in json.loads(row[0])]

    def put(self, scope: RunScope, index: int, stamp: VersionStamp) -> None:
        with self._fenced() as db:
            db.execute(
                "INSERT INTO langgraph_stamps (thread_id, run_id, path, idx, stamp,"
                " tenant_id) VALUES (?, ?, ?, ?, ?, " + TENANT + ") ON CONFLICT"
                " (thread_id, run_id, path, idx) DO UPDATE SET stamp = excluded.stamp",
                (
                    scope.thread_id,
                    scope.run_id,
                    stamp_path(scope),
                    index,
                    stamp.model_dump_json(),
                    scope.thread_id,
                ),
            )

    def latest(self, thread_id: str) -> tuple[str, Stamped] | None:
        with self._db() as db:
            run = db.execute(
                "SELECT run_id FROM langgraph_runs WHERE thread_id = ?", (thread_id,)
            ).fetchone()
            if run is None:
                return None
            rows = db.execute(
                "SELECT path, stamp FROM langgraph_stamps WHERE thread_id = ?"
                " AND run_id = ? ORDER BY idx",
                (thread_id, run[0]),
            ).fetchall()
        return run[0], stamped(rows)

    def for_run(self, thread_id: str, run_id: str) -> Stamped:
        with self._db() as db:
            rows = db.execute(
                "SELECT path, stamp FROM langgraph_stamps WHERE thread_id = ?"
                " AND run_id = ? ORDER BY path, idx",
                (thread_id, run_id),
            ).fetchall()
        return stamped(rows)


class SQLiteSegmentStore(_Store, SegmentStore):
    """The segment a thread's current run is in: one per `start`/`resume` call.

    A pause ends a segment, and so does a kill (the AG-UI run it streamed stays
    open); either way the next call is the next segment.
    """

    SCHEMA = (
        "CREATE TABLE IF NOT EXISTS langgraph_segments"
        " (thread_id TEXT PRIMARY KEY, segment INTEGER NOT NULL)",
    )

    def first(self, thread_id: str) -> int:
        return self._run(thread_id, "0")

    def next(self, thread_id: str) -> int:
        return self._run(thread_id, "segment + 1")

    def _run(self, thread_id: str, update: Literal["0", "segment + 1"]) -> int:
        with self._fenced() as db:
            (segment,) = db.execute(
                "INSERT INTO langgraph_segments (thread_id, segment, tenant_id)"
                " VALUES (?, 0, " + TENANT + ") ON CONFLICT (thread_id)"
                " DO UPDATE SET segment = " + update + " RETURNING segment",
                (thread_id, thread_id),
            ).fetchone()
        return segment


class SQLiteAnswerStore(_Store, AnswerStore):
    """Typed answers delivered to a thread's open questions, with their arrival time.

    Saved before the run continues and replayed by every later resume until
    their question closes; LangGraph keeps a resume value only in memory.
    """

    SCHEMA = (
        "CREATE TABLE IF NOT EXISTS langgraph_answers (thread_id TEXT NOT NULL,"
        " approval_id TEXT NOT NULL, answer TEXT NOT NULL, received_at REAL"
        " NOT NULL, PRIMARY KEY (thread_id, approval_id))",
    )

    def deliver(
        self,
        thread_id: str,
        open_ids: Mapping[str, str],
        given: Mapping[str, object],
        now: float,
    ) -> dict[str, tuple[JsonValue, float]]:
        rows = answer_rows(thread_id, given, now)
        with self._fenced() as db:  # one transaction
            db.executemany(
                "INSERT INTO langgraph_answers (thread_id, approval_id, answer,"
                " received_at, tenant_id) VALUES (?, ?, ?, ?, " + TENANT + ")"
                " ON CONFLICT (thread_id, approval_id) DO UPDATE SET"
                " answer = excluded.answer, received_at = excluded.received_at",
                [(*row, thread_id) for row in rows],
            )
            saved = db.execute(
                "SELECT approval_id, answer, received_at FROM langgraph_answers"
                " WHERE thread_id = ?",
                (thread_id,),
            ).fetchall()
            db.executemany(
                "DELETE FROM langgraph_answers WHERE thread_id = ? AND approval_id = ?",
                [(thread_id, a) for a, _, _ in saved if a not in open_ids],
            )
        return still_open(saved, open_ids)


class SQLiteSandboxLog(_Store, SandboxLog, SandboxIndex):
    """A run's finished contained commands, in finish order, and the index of
    the sandboxes the harness created (F7, ADR 0096).

    `seq` numbers appends in commit order, so the order a run reads is the
    order its commands finished; a second append for a scope changes nothing.
    """

    def append(self, scope: RunScope, command: JsonValue) -> None:
        with self._fenced() as db:
            db.execute(
                "INSERT OR IGNORE INTO sandbox_log (thread_id, run_id, path, command,"
                " tenant_id) VALUES (?, ?, ?, ?, " + TENANT + ")",
                (*scope_key(scope), json_text(command), scope.thread_id),
            )

    def commands(self, thread_id: str, run_id: str) -> list[JsonValue]:
        with self._db() as db:
            rows = db.execute(
                "SELECT command FROM sandbox_log WHERE thread_id = ? AND run_id = ?"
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
                " VALUES (?, ?, ?, " + TENANT + ")"
                " ON CONFLICT (name) DO UPDATE SET backend = excluded.backend,"
                " expires_at = excluded.expires_at, built = 0",
                (name, backend, expires_at, thread_id),
            )

    def built(self, name: str) -> None:
        with self._fenced() as db:
            db.execute("UPDATE sandboxes SET built = 1 WHERE name = ?", (name,))

    def building(self, name: str) -> bool:
        with self._db() as db:
            row = db.execute(
                "SELECT built FROM sandboxes WHERE name = ?", (name,)
            ).fetchone()
        return row is not None and not row[0]

    def touch(self, name: str, expires_at: float) -> None:
        with self._fenced() as db:
            db.execute(
                "UPDATE sandboxes SET expires_at = ? WHERE name = ?",
                (expires_at, name),
            )

    def untrack(self, name: str) -> None:
        with self._fenced() as db:
            db.execute("DELETE FROM sandboxes WHERE name = ?", (name,))

    def tracked(self, name: str) -> str | None:
        with self._db() as db:
            row = db.execute(
                "SELECT backend FROM sandboxes WHERE name = ?", (name,)
            ).fetchone()
        return None if row is None else row[0]

    def expired(self, backend: str, now: float) -> list[str]:
        with self._db() as db:
            rows = db.execute(
                "SELECT name FROM sandboxes WHERE backend = ? AND expires_at <= ?"
                " ORDER BY name",
                (backend, now),
            ).fetchall()
        return [name for (name,) in rows]


class SQLiteRunFiles(_Store, RunFiles):
    """Tools' full outputs over the agent's limit, with their run (F5).

    One row per (thread, run, effect path). A step that runs again writes its
    file again: the result it returns is the one the model sees, so the file
    must be that result's.
    """

    def put(self, scope: RunScope, data: bytes) -> RunFile:
        saved = RunFile(path=file_path(scope), size=len(data))
        with self._fenced() as db:
            db.execute(
                "INSERT INTO run_files (thread_id, run_id, path, data, tenant_id)"
                " VALUES (?, ?, ?, ?, " + TENANT + ") ON CONFLICT"
                " (thread_id, run_id, path) DO UPDATE SET data = excluded.data",
                (scope.thread_id, scope.run_id, saved.path, data, scope.thread_id),
            )
        return saved

    def read(
        self,
        thread_id: str,
        run_id: str,
        path: str,
        *,
        offset: int = 0,
        limit: int | None = None,
    ) -> bytes:
        check_window(offset, limit)
        with self._db() as db:
            row = db.execute(
                "SELECT substr(data, ?, coalesce(?, length(data))) FROM run_files"
                " WHERE thread_id = ? AND run_id = ? AND path = ?",
                (offset + 1, limit, thread_id, run_id, path),
            ).fetchone()
        if row is None:
            raise FileNotFoundError(f"{path!r} is not a file of this run")
        return bytes(row[0] or b"")


class SQLiteInboxStore(_Store, InboxTransactions):
    """Durable input and run control (K10)."""

    @contextmanager
    def _inbox_db(self, *, write: bool) -> Generator[Query]:
        with self._fenced() if write else self._db() as db:
            yield db.execute


class SQLiteAuditLog(_Store, AuditLog):
    """`audit(...)`: one row per line, never rewritten (S3)."""

    def write(self, line: AuditLine) -> None:
        with self._db() as db:
            db.execute(
                "INSERT INTO audit (at, who, tenant_id, action, thread_id, run_id,"
                " outcome, detail) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                audit_row(line),
            )

    def lines(self, *, tenant_id: str | None = None) -> list[AuditLine]:
        with self._db() as db:
            rows = db.execute(
                "SELECT at, who, tenant_id, action, thread_id, run_id, outcome,"
                " detail FROM audit WHERE ? IS NULL OR tenant_id = ? ORDER BY seq",
                (tenant_id, tenant_id),
            ).fetchall()
        return [audit_line(row) for row in rows]


FEEDBACK_COLUMNS = "thread_id, run_id, tenant_id, user_id, rating, labels, comment, at"


class SQLiteFeedbackStore(_Store, FeedbackStore):
    """`feedback(seq, ...)`: one row per feedback given, never rewritten (E4)."""

    def add(self, feedback: Feedback) -> None:
        with self._db() as db:
            db.execute(
                f"INSERT INTO feedback ({FEEDBACK_COLUMNS})"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                feedback_row(feedback),
            )

    def run(self, thread_id: str, run_id: str, *, tenant_id: str) -> list[Feedback]:
        with self._db() as db:
            rows = db.execute(
                f"SELECT {FEEDBACK_COLUMNS} FROM feedback WHERE tenant_id = ?"
                " AND thread_id = ? AND run_id = ? ORDER BY seq",
                (tenant_id, thread_id, run_id),
            ).fetchall()
        return [feedback_entry(row) for row in rows]


class SQLiteThreadOwners(_Store, ThreadOwners):
    """`threads(thread_id, tenant_id, user_id, created_at)`: each thread's owner,
    set once by the first claim (S3)."""

    def claim(self, thread_id: str, *, tenant_id: str, user_id: str) -> str:
        with self._db() as db:
            db.execute(
                "INSERT OR IGNORE INTO threads (thread_id, tenant_id, user_id,"
                " created_at) VALUES (?, ?, ?, ?)",
                (thread_id, tenant_id, user_id, time.time()),
            )
            (owner,) = db.execute(
                "SELECT tenant_id FROM threads WHERE thread_id = ?", (thread_id,)
            ).fetchone()
        return owner

    def owner(self, thread_id: str) -> str | None:
        with self._db() as db:
            row = db.execute(
                "SELECT tenant_id FROM threads WHERE thread_id = ?", (thread_id,)
            ).fetchone()
        return None if row is None else row[0]


class SQLiteAPIKeys(_Store, APIKeyRows):
    """`api_keys(...)`: each key's record and its secret's digest, never the secret."""

    def add(self, key: APIKey, digest: str) -> None:
        with self._db() as db:
            db.execute(
                "INSERT INTO api_keys (key_id, digest, user_id, tenant_id, created_at,"
                " revoked_at) VALUES (?, ?, ?, ?, ?, ?)",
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
                " FROM api_keys WHERE digest = ?",
                (digest,),
            ).fetchone()
        return None if row is None else api_key(row)

    def revoke(self, key_id: str, at: float) -> None:
        with self._db() as db:
            db.execute(
                "UPDATE api_keys SET revoked_at = ?"
                " WHERE key_id = ? AND revoked_at IS NULL",
                (at, key_id),
            )


class SQLiteMCPTokenRows(_Store, MCPTokenRows):
    """`mcp_tokens(server, user_id, tenant_id, kind, sealed, updated_at)`: sealed
    MCP OAuth blobs (S4); the store never sees them in plain text."""

    def get(
        self, *, server: str, user_id: str, tenant_id: str, kind: TokenKind
    ) -> bytes | None:
        with self._db() as db:
            row = db.execute(
                "SELECT sealed FROM mcp_tokens WHERE server = ? AND user_id = ?"
                " AND tenant_id = ? AND kind = ?",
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
                " updated_at) VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT (server, user_id,"
                " tenant_id, kind) DO UPDATE SET sealed = excluded.sealed,"
                " updated_at = excluded.updated_at",
                (server, user_id, tenant_id, kind, sealed, time.time()),
            )


class SQLiteTimeline(_Store, Timeline):
    """`timeline(seq, thread_id, run_id, path, kind, fact)`: one row per fact,
    numbered in the order first noted; a replacing note keeps its number."""

    def note(
        self, scope: RunScope, kind: Kind, fact: dict[str, JsonValue], *, first: bool
    ) -> None:
        conflict = (
            " ON CONFLICT DO NOTHING"
            if first
            else " ON CONFLICT (thread_id, run_id, path, kind)"
            " DO UPDATE SET fact = excluded.fact"
        )
        with self._fenced() as db:
            db.execute(
                "INSERT INTO timeline (thread_id, run_id, path, kind, fact, tenant_id)"
                " VALUES (?, ?, ?, ?, ?, " + TENANT + ")" + conflict,
                (*scope_key(scope), kind, json_text(fact), scope.thread_id),
            )

    def facts(self, thread_id: str, *, tenant_id: str | None = None) -> list[Fact]:
        with self._db() as db:
            rows = db.execute(
                "SELECT seq, run_id, path, kind, fact FROM timeline"
                " WHERE thread_id = ? AND (? IS NULL OR tenant_id = ?) ORDER BY seq",
                (thread_id, tenant_id, tenant_id),
            ).fetchall()
        return [timeline_fact(row) for row in rows]


class SQLiteForkLog(_Store, ForkLog):
    """`forks(run_id, thread_id, source_thread, source_run, from_step)`: each
    fork's source, the first record per run kept (S8)."""

    def put(self, thread_id: str, run_id: str, source: ForkSource) -> None:
        with self._fenced() as db:
            db.execute(
                "INSERT OR IGNORE INTO forks (run_id, thread_id, source_thread,"
                " source_run, from_step, tenant_id) VALUES (?, ?, ?, ?, ?, "
                + TENANT
                + ")",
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
                " WHERE run_id = ?",
                (run_id,),
            ).fetchone()
        return None if row is None else fork_source(row)


class SQLiteRunRequests(_Store, RunRequests):
    """Code-version records for in-process starts and forks."""

    def put(self, thread_id: str, request: RunRequest) -> None:
        with self._fenced() as db:
            db.execute(
                "INSERT INTO run_requests (thread_id, run_id, request, tenant_id)"
                " VALUES (?, ?, ?, " + TENANT + ")",
                (thread_id, request.run_id, request.model_dump_json(), thread_id),
            )

    def get(self, thread_id: str, run_id: str) -> RunRequest | None:
        with self._db() as db:
            row = db.execute(
                "SELECT request FROM run_requests WHERE thread_id = ? AND run_id = ?",
                (thread_id, run_id),
            ).fetchone()
        return None if row is None else RunRequest.model_validate_json(row[0])


class SQLiteRetentionStore(_Store, RetentionStore, RunContents):
    """The retention job's stubs, one per retained run, and the deletes that make
    them (S9, ADR 0140): plain SQL per table, one fenced transaction per run.

    The stubs' last outbox numbers keep a deleted number from being reused (C5)."""

    def put(self, stub: RetentionStub) -> None:
        with self._fenced() as db:
            _put_stub(db, stub)

    def get(self, thread_id: str, run_id: str) -> RetentionStub | None:
        with self._db() as db:
            row = db.execute(
                "SELECT tenant_id, ledger_keys, cost_usd, ended_at FROM"
                " retention_stubs WHERE thread_id = ? AND run_id = ?",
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
        with self._db() as db:
            rows = db.execute(
                "SELECT o.key, o.event, o.at, o.tenant_id FROM outbox o JOIN"
                " (SELECT max(seq) AS seq FROM outbox WHERE substr(key, 1, ?) = ?"
                " GROUP BY json_extract(key, '$[0]'), json_extract(key, '$[1]'))"
                " last ON last.seq = o.seq ORDER BY o.seq",
                (len(prefix), prefix),
            ).fetchall()
        return latest_runs([ended_run(*row) for row in rows])

    def forget(self, run: EndedRun) -> bool:
        ids = (run.thread_id, run.run_id)
        prefix = run_prefix(*ids)
        events = "FROM outbox WHERE substr(key, 1, ?) = ?"
        with self._fenced() as db:
            (last_seq,) = db.execute(
                f"SELECT max(seq) {events}", (len(prefix), prefix)
            ).fetchone()
            if last_seq is None:
                return False  # another job forgot it first
            keys = db.execute(
                "SELECT s.key, s.path FROM ledger_scopes s JOIN ledger l"
                " ON l.key = s.key WHERE s.thread_id = ? AND s.run_id = ?"
                " ORDER BY s.path, s.key",
                ids,
            ).fetchall()
            db.executemany(
                "UPDATE ledger SET result = ? WHERE key = ? AND status = 'done'",
                [(spent(path), key) for key, path in keys],
            )
            for table in (*RUN_TABLES, "ledger_scopes"):
                db.execute(
                    f"DELETE FROM {table} WHERE thread_id = ? AND run_id = ?", ids
                )
            db.execute(f"DELETE {events}", (len(prefix), prefix))
            if run.latest:
                for table in THREAD_TABLES:
                    db.execute(f"DELETE FROM {table} WHERE thread_id = ?", ids[:1])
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
    db: sqlite3.Connection, stub: RetentionStub, last_seq: int | None = None
) -> None:
    db.execute(
        "INSERT OR IGNORE INTO retention_stubs (thread_id, run_id, tenant_id,"
        " ledger_keys, cost_usd, ended_at, last_seq) VALUES (?, ?, ?, ?, ?, ?, ?)",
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


class SQLiteSpendStore(_Store, SpendStore):
    """The local batch store. A token and all its deltas commit together."""

    @staticmethod
    def _totals(db: sqlite3.Connection, keys: Sequence[str]) -> dict[str, Spent]:
        result = {}
        now = time.time()
        for key in keys:
            row = db.execute(
                "SELECT usd, tokens, requests, unpriced FROM spend_counters"
                " WHERE key = ? AND (expires_at IS NULL OR expires_at > ?)",
                (key, now),
            ).fetchone()
            result[key] = (
                Spent()
                if row is None
                else Spent(
                    usd=row[0],
                    tokens=row[1],
                    requests=row[2],
                    unpriced_requests=row[3],
                )
            )
        return result

    async def get_many(self, keys: Sequence[str]) -> Mapping[str, Spent]:
        with self._db() as db:
            # One read snapshot across all windows and their allowances.
            db.execute("BEGIN")
            return self._totals(db, keys)

    async def add_many(self, entries: Sequence[SpendEntry]) -> Mapping[str, Spent]:
        if any(entry.ttl_s is not None and entry.ttl_s <= 0 for entry in entries):
            raise ValueError("Spend entry ttl_s must be positive")
        with self._fenced() as db:
            keys = [entry.key for entry in entries]
            totals = self._totals(db, keys)
            now = time.time()
            tenant = spend_tenant.get()
            for entry in entries:
                expiry = None if entry.ttl_s is None else now + entry.ttl_s
                if entry.token is not None:
                    claimed = db.execute(
                        "INSERT INTO spend_tokens (key, token, expires_at, tenant_id)"
                        " VALUES (?, ?, ?, ?)"
                        " ON CONFLICT (key, token) DO UPDATE SET expires_at = excluded.expires_at"
                        " WHERE spend_tokens.expires_at <= ? RETURNING 1",
                        (entry.key, entry.token, expiry, tenant, now),
                    ).fetchone()
                    if claimed is None:
                        continue
                old = totals[entry.key]
                total = Spent(
                    usd=old.usd + entry.usd,
                    tokens=old.tokens + entry.tokens,
                    requests=old.requests + entry.requests,
                    unpriced_requests=old.unpriced_requests + entry.unpriced,
                )
                db.execute(
                    "INSERT INTO spend_counters"
                    " (key, usd, tokens, requests, unpriced, expires_at, tenant_id)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?)"
                    " ON CONFLICT (key) DO UPDATE SET usd = excluded.usd,"
                    " tokens = excluded.tokens, requests = excluded.requests,"
                    " unpriced = excluded.unpriced, expires_at = excluded.expires_at",
                    (
                        entry.key,
                        str(total.usd),
                        total.tokens,
                        total.requests,
                        total.unpriced_requests,
                        expiry,
                        tenant,
                    ),
                )
                totals[entry.key] = total
            return totals


class SQLiteStartKeys(_Store, StartKeys):
    """`start_keys(...)`: one row per tenant and key, claimed once (S5)."""

    def claim(
        self,
        tenant_id: str,
        key: str,
        *,
        request: str,
        thread_id: str,
        after: int,
        claimed_at: float,
    ) -> StartKey | None:
        with self._db() as db:
            inserted = db.execute(
                "INSERT INTO start_keys (tenant_id, key, request, thread_id, after_seq,"
                " claimed_at) VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT DO NOTHING",
                (tenant_id, key, request, thread_id, after, claimed_at),
            ).rowcount
            if inserted:
                return None
            row = db.execute(
                f"SELECT {START_KEY_COLUMNS} FROM start_keys"
                " WHERE tenant_id = ? AND key = ?",
                (tenant_id, key),
            ).fetchone()
        assert row is not None  # keys are never deleted once settled
        return start_key(row)

    def get(self, tenant_id: str, key: str) -> StartKey | None:
        with self._db() as db:
            row = db.execute(
                f"SELECT {START_KEY_COLUMNS} FROM start_keys"
                " WHERE tenant_id = ? AND key = ?",
                (tenant_id, key),
            ).fetchone()
        return None if row is None else start_key(row)

    def settle(self, tenant_id: str, key: str, run_id: str) -> None:
        with self._db() as db:
            db.execute(
                "UPDATE start_keys SET run_id = ?"
                " WHERE tenant_id = ? AND key = ? AND run_id IS NULL",
                (run_id, tenant_id, key),
            )

    def release(self, tenant_id: str, key: str, *, claimed_at: float) -> None:
        with self._db() as db:
            db.execute(
                "DELETE FROM start_keys WHERE tenant_id = ? AND key = ?"
                " AND run_id IS NULL AND claimed_at = ?",
                (tenant_id, key, claimed_at),
            )

    def take_over(
        self,
        tenant_id: str,
        key: str,
        *,
        stale_before: float,
        claimed_at: float,
        after: int,
    ) -> bool:
        with self._db() as db:
            return (
                db.execute(
                    "UPDATE start_keys SET claimed_at = ?, after_seq = ?"
                    " WHERE tenant_id = ? AND key = ? AND run_id IS NULL"
                    " AND claimed_at < ?",
                    (claimed_at, after, tenant_id, key, stale_before),
                ).rowcount
                == 1
            )


# Changes made after the first ones, oldest first: append, never edit or reorder.
_LATER = (
    # ADR 0080: a run's context and an ask gone stale.
    "ALTER TABLE recorded_runs ADD COLUMN context TEXT",
    "ALTER TABLE recorded_asks ADD COLUMN stale TEXT",
    # F5 (#163): tools' full outputs over the agent's limit (`SQLiteRunFiles`).
    "CREATE TABLE IF NOT EXISTS run_files (thread_id TEXT NOT NULL,"
    " run_id TEXT NOT NULL, path TEXT NOT NULL, data BLOB NOT NULL,"
    " PRIMARY KEY (thread_id, run_id, path))",
    # F7 (#160): contained commands and the sandboxes the harness made.
    "CREATE TABLE IF NOT EXISTS sandbox_log (seq INTEGER PRIMARY KEY"
    " AUTOINCREMENT, thread_id TEXT NOT NULL, run_id TEXT NOT NULL,"
    " path TEXT NOT NULL, command TEXT NOT NULL, UNIQUE (thread_id, run_id, path))",
    "CREATE TABLE IF NOT EXISTS sandboxes (name TEXT PRIMARY KEY,"
    " backend TEXT NOT NULL, expires_at REAL NOT NULL,"
    " built INTEGER NOT NULL DEFAULT 0)",
    # ADR 0095 (#184): the state a run that continued its thread started from.
    "ALTER TABLE recorded_runs ADD COLUMN previous TEXT",
    # S3 (#176): thread owners, API keys, the audit trail, and every run row's tenant.
    *TENANCY,
    # F9 (#132, ADR 0110): a question's answer, beside the decisions.
    "ALTER TABLE approvals ADD COLUMN choice TEXT",
    # S4 (#103, ADR 0119): MCP OAuth tokens and client records, sealed per tenant.
    "CREATE TABLE IF NOT EXISTS mcp_tokens (server TEXT NOT NULL,"
    " user_id TEXT NOT NULL, tenant_id TEXT NOT NULL, kind TEXT NOT NULL,"
    " sealed BLOB NOT NULL, updated_at REAL NOT NULL,"
    " PRIMARY KEY (server, user_id, tenant_id, kind))",
    # F8 (#223): batch counter and replay markers.
    "CREATE TABLE IF NOT EXISTS spend_counters (key TEXT PRIMARY KEY, usd TEXT NOT NULL,"
    " tokens INTEGER NOT NULL, requests INTEGER NOT NULL, unpriced INTEGER NOT NULL,"
    " expires_at REAL, tenant_id TEXT)",
    "CREATE TABLE IF NOT EXISTS spend_tokens (key TEXT NOT NULL, token TEXT NOT NULL,"
    " expires_at REAL, tenant_id TEXT, PRIMARY KEY (key, token))",
    "ALTER TABLE model_call_marks ADD COLUMN spend_calls TEXT",
    # S8 (#51, ADR 0122): the run timeline and each fork's source.
    *INSPECTION,
    # S8 (#51, ADR 0122): the outbox numbers its rows without AUTOINCREMENT, so
    # appending to one thread changes no row another thread's history reads
    # (`sqlite_sequence`); `outbox_floor` keeps the old counter, never reused.
    *OUTBOX_NUMBERING,
    # E1 (ADR 0135): add public effect data without rewriting existing rows.
    "ALTER TABLE recordings ADD COLUMN effect TEXT",
    "ALTER TABLE recordings ADD COLUMN replayable INTEGER NOT NULL DEFAULT 1",
    "ALTER TABLE recorded_runs ADD COLUMN trace_id TEXT",
    "ALTER TABLE recorded_runs ADD COLUMN finished TEXT",
    "ALTER TABLE recorded_runs ADD COLUMN redact INTEGER DEFAULT 0",
    # S5 (#181, ADR 0120): the start keys behind Idempotency-Key and webhook ids.
    "CREATE TABLE IF NOT EXISTS start_keys (tenant_id TEXT NOT NULL,"
    " key TEXT NOT NULL, request TEXT NOT NULL, thread_id TEXT NOT NULL,"
    " after_seq INTEGER NOT NULL, run_id TEXT, claimed_at REAL NOT NULL,"
    " PRIMARY KEY (tenant_id, key))",
    # S9 (#128, ADR 0140): when each event was stored, so a run's end has a time;
    # events stored before count as stored when this change ran. Then the stubs,
    # each with its run's last outbox number.
    "ALTER TABLE outbox ADD COLUMN at REAL",
    "UPDATE outbox SET at = (julianday('now') - 2440587.5) * 86400.0 WHERE at IS NULL",
    "CREATE TABLE IF NOT EXISTS retention_stubs (thread_id TEXT NOT NULL,"
    " run_id TEXT NOT NULL, tenant_id TEXT, ledger_keys TEXT NOT NULL,"
    " cost_usd REAL, ended_at REAL NOT NULL, last_seq INTEGER,"
    " PRIMARY KEY (thread_id, run_id))",
    "CREATE INDEX IF NOT EXISTS retention_stubs_last_seq ON retention_stubs (last_seq)",
    # S7 (#56): SQLite stays in-process but records the version of starts and forks.
    "CREATE TABLE IF NOT EXISTS run_requests (thread_id TEXT NOT NULL,"
    " run_id TEXT NOT NULL, request TEXT NOT NULL, tenant_id TEXT,"
    " PRIMARY KEY (thread_id, run_id))",
    # F3 (#164, ADR 0142): the built-in memory, Harness 0.82's SqliteMemoryStore
    # tables as the library writes them, so its own setup finds them made.
    "CREATE TABLE IF NOT EXISTS memory_files (path TEXT PRIMARY KEY, content TEXT"
    " NOT NULL, version INTEGER NOT NULL, last_operation_id TEXT, write_metadata TEXT)",
    "CREATE TABLE IF NOT EXISTS memory_operations (id TEXT PRIMARY KEY, fingerprint"
    " TEXT NOT NULL, version TEXT, existed INTEGER NOT NULL)",
    "CREATE TABLE IF NOT EXISTS memory_metadata (id INTEGER PRIMARY KEY CHECK"
    " (id = 1), generation INTEGER NOT NULL)",
    # S3 (ADR 0105): every row a run writes carries its tenant; the provider tags
    # each memory and receipt with its scope's (ADR 0142).
    *(
        f"ALTER TABLE {table} ADD COLUMN tenant_id TEXT"
        for table in ("memory_files", "memory_operations", "memory_metadata")
    ),
    # K10 (#177): input, lifecycle and the durable boundary recording.
    RUNS,
    ENTRIES.format(identity="INTEGER PRIMARY KEY AUTOINCREMENT"),
    UNREAD,
    READS,
    # E4 (#178, ADR 0141): feedback on runs, per tenant.
    "CREATE TABLE IF NOT EXISTS feedback (seq INTEGER PRIMARY KEY AUTOINCREMENT,"
    " thread_id TEXT NOT NULL, run_id TEXT NOT NULL, tenant_id TEXT NOT NULL,"
    " user_id TEXT NOT NULL, rating REAL NOT NULL, labels TEXT NOT NULL,"
    " comment TEXT, at REAL NOT NULL)",
    "CREATE INDEX IF NOT EXISTS feedback_run ON feedback"
    " (tenant_id, thread_id, run_id, seq)",
)

_CHANGES = [
    Migration(v=v, sql=sql)
    for v, sql in enumerate(
        (
            # The first changes: every table as it stood when migrations began.
            FENCES,
            *SQLiteApprovalStore.SCHEMA,
            *SQLitePinStore.SCHEMA,
            *SQLiteOutboxStore.SCHEMA,
            *SQLiteLedgerStore.SCHEMA,
            *SQLiteRecordingStore.SCHEMA,
            *SQLiteAttemptStore.SCHEMA,
            *SQLiteCallMarks.SCHEMA,
            *SQLiteStampLog.SCHEMA,
            *SQLiteSegmentStore.SCHEMA,
            *SQLiteAnswerStore.SCHEMA,
            *_LATER,
        ),
        start=1,
    )
]


def schema_version(path: Path) -> int:
    """The version the SQLite file at `path` is at, read on a read-only
    connection, so nothing is created or migrated (the inspector, #51)."""
    with closing(sqlite3.connect(Path(path).as_uri() + "?mode=ro", uri=True)) as db:
        return version(db)


def migrations() -> list[Migration]:
    """Every SQLite store's schema as numbered changes, oldest first (#92)."""
    return list(_CHANGES)
