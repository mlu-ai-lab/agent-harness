import json
import sqlite3
import time
from collections.abc import Generator, Sequence
from contextlib import closing, contextmanager
from pathlib import Path

from pydantic import JsonValue

from contract.approvals import ApprovalStore
from contract.attempts import AttemptStore
from contract.fence import ThreadLock
from contract.ledger import LedgerEntry, LedgerIndex, LedgerRecord, LedgerStore
from contract.outbox import OutboxStore
from contract.pinning import PinStore
from contract.recording import (
    RecordedDecision,
    RecordedRun,
    Recording,
    RecordingStore,
    RunRecords,
)
from contract.runs import AnswerStore, SegmentStore, StampLog
from kernel.brain import Pins
from kernel.effects import Decision, EffectResult
from kernel.ids import RunScope


class _Store:
    """One SQLite file shared by every store: `SCHEMA` is created when it opens.

    Each operation opens its own short-lived connection (ADR 0009).
    """

    SCHEMA: tuple[str, ...] = ()

    def __init__(self, path: Path):
        self.path = path
        with self._db() as db:
            for statement in self.SCHEMA:
                db.execute(statement)

    @contextmanager
    def _db(self) -> Generator[sqlite3.Connection]:
        with closing(connect(self.path)) as db:
            yield db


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


def _scope_key(scope: RunScope) -> tuple[str, str, str]:
    return (
        scope.thread_id,
        scope.run_id,
        json.dumps(list(scope.path), ensure_ascii=False),
    )


class SQLiteApprovalStore(_Store, ApprovalStore):
    """One decision per run scope; the first one recorded is kept and never rewritten.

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

    def get(self, scope: RunScope) -> Decision | None:
        with self._db() as db:
            row = db.execute(
                "SELECT args_hash, approved, approver, message FROM approvals"
                " WHERE thread_id=? AND run_id=? AND path=?",
                _scope_key(scope),
            ).fetchone()
        if row is None:
            return None
        return Decision(
            args_hash=row[0], approved=bool(row[1]), approver=row[2], message=row[3]
        )

    def put(self, scope: RunScope, decision: Decision) -> None:
        with self._db() as db:
            db.execute(
                "INSERT OR IGNORE INTO approvals VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    *_scope_key(scope),
                    decision.args_hash,
                    int(decision.approved),
                    decision.approver,
                    decision.message,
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
                _scope_key(scope),
            ).fetchone()
        return None if row is None else Pins.model_validate_json(row[0])

    def put(self, scope: RunScope, pins: Pins) -> None:
        with self._db() as db:
            db.execute(
                "INSERT OR IGNORE INTO pins VALUES (?, ?, ?, ?)",
                (*_scope_key(scope), pins.model_dump_json()),
            )


class SQLiteOutboxStore(_Store, OutboxStore):
    """`outbox(seq, key, event)`: one row per key, numbered densely in commit order.

    `append` looks the key up and inserts it in one write transaction, so a
    duplicate never reaches the insert: SQLite's AUTOINCREMENT would consume a
    number on a conflicting insert, leaving a gap a tailing reader would wait on.
    AUTOINCREMENT still keeps a number from ever being reused. SQLite has one
    writer at a time, so numbers commit in order and a reader never sees n + 1
    before n.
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
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                row = db.execute(
                    "SELECT seq FROM outbox WHERE key=?", (key,)
                ).fetchone()
                if row is None:
                    row = db.execute(
                        "INSERT INTO outbox (key, event) VALUES (?, ?) RETURNING seq",
                        (key, encoded),
                    ).fetchone()
                db.execute("COMMIT")
            except BaseException:
                if db.in_transaction:  # a failed COMMIT may have rolled back already
                    db.execute("ROLLBACK")
                raise
        return row[0]

    def read(self, after: int = 0) -> list[dict[str, JsonValue]]:
        with self._db() as db:
            rows = db.execute(
                "SELECT event FROM outbox WHERE seq > ? ORDER BY seq", (after,)
            ).fetchall()
        return [json.loads(event) for (event,) in rows]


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
        with self._db() as db:
            row = db.execute(
                "SELECT status, result FROM ledger WHERE key=?", (key,)
            ).fetchone()
        return None if row is None else _entry(*row)

    def start(self, key: str) -> None:
        with self._db() as db:
            try:
                db.execute("INSERT INTO ledger VALUES (?, 'started', NULL)", (key,))
            except sqlite3.IntegrityError:
                raise KeyError(key) from None

    def finish(self, key: str, result: EffectResult) -> None:
        with self._db() as db:
            db.execute(
                "UPDATE ledger SET status='done', result=? WHERE key=? AND status='started'",
                (result.model_dump_json(exclude={"status"}), key),
            )

    def clear(self, key: str) -> None:
        with self._db() as db:
            db.execute("DELETE FROM ledger WHERE key=? AND status='started'", (key,))

    def record(self, key: str, scope: RunScope, tool: str) -> None:
        with self._db() as db:
            db.execute(
                "INSERT OR IGNORE INTO ledger_scopes VALUES (?, ?, ?, ?, ?)",
                (key, *_scope_key(scope), tool),
            )

    def under(self, scope: RunScope) -> list[LedgerRecord]:
        with self._db() as db:
            rows = db.execute(
                "SELECT s.path, s.tool, l.status, l.result FROM ledger_scopes s"
                " JOIN ledger l ON l.key = s.key WHERE s.thread_id=? AND s.run_id=?",
                (scope.thread_id, scope.run_id),
            ).fetchall()
        records = []
        for path, tool, status, result in rows:
            entry_path = tuple(json.loads(path))
            # A path prefix, element by element: agent:0.1 never matches agent:0.10.
            if entry_path[: len(scope.path)] != scope.path:
                continue
            records.append(
                LedgerRecord(path=entry_path, tool=tool, entry=_entry(status, result))
            )
        return sorted(records, key=lambda record: record.path)


def _entry(status: str, result: str | None) -> LedgerEntry:
    parsed = None if result is None else EffectResult.model_validate_json(result)
    return LedgerEntry.model_validate({"status": status, "result": parsed})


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

    def put(self, recording: Recording) -> None:
        scope = RunScope(
            thread_id=recording.thread_id,
            run_id=recording.run_id,
            path=recording.path,
        )
        with self._db() as db:
            db.execute(
                "INSERT OR IGNORE INTO recordings VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    *_scope_key(scope),
                    recording.attempt,
                    recording.kind,
                    recording.request_hash,
                    _json(recording.result),
                ),
            )

    def run(self, run_id: str) -> list[Recording]:
        with self._db() as db:
            rows = db.execute(
                "SELECT thread_id, path, attempt, kind, request_hash, result"
                " FROM recordings WHERE run_id=? ORDER BY thread_id, path, attempt",
                (run_id,),
            ).fetchall()
        return [
            Recording(
                thread_id=thread_id,
                run_id=run_id,
                path=tuple(json.loads(path)),
                attempt=attempt,
                kind=kind,
                request_hash=request_hash,
                result=json.loads(result),
            )
            for thread_id, path, attempt, kind, request_hash, result in rows
        ]

    def begin(self, run: RecordedRun) -> None:
        with self._db() as db:
            db.execute(
                "INSERT OR IGNORE INTO recorded_runs VALUES (?, ?, ?, ?, ?)",
                (run.run_id, run.thread_id, run.agent, run.task, run.max_cost_usd),
            )

    def started(self, run_id: str) -> RecordedRun | None:
        with self._db() as db:
            row = db.execute(
                "SELECT thread_id, agent, task, max_cost_usd FROM recorded_runs"
                " WHERE run_id=?",
                (run_id,),
            ).fetchone()
        if row is None:
            return None
        thread_id, agent, task, max_cost_usd = row
        return RecordedRun(
            thread_id=thread_id,
            run_id=run_id,
            agent=agent,
            task=task,
            max_cost_usd=max_cost_usd,
        )

    def decide(self, decided: RecordedDecision) -> None:
        scope = RunScope(
            thread_id=decided.thread_id, run_id=decided.run_id, path=decided.path
        )
        decision = decided.decision
        with self._db() as db:
            db.execute(
                "INSERT OR IGNORE INTO recorded_asks VALUES (?, ?, ?, ?, ?, ?)",
                (
                    *_scope_key(scope),
                    decided.approval_id,
                    decided.args_hash,
                    None if decision is None else decision.model_dump_json(),
                ),
            )

    def decisions(self, run_id: str) -> list[RecordedDecision]:
        """In the order they were recorded."""
        with self._db() as db:
            rows = db.execute(
                "SELECT thread_id, path, approval_id, args_hash, decision"
                " FROM recorded_asks WHERE run_id=? ORDER BY rowid",
                (run_id,),
            ).fetchall()
        return [
            RecordedDecision(
                thread_id=thread_id,
                run_id=run_id,
                path=tuple(json.loads(path)),
                approval_id=approval_id,
                args_hash=args_hash,
                decision=None
                if decision is None
                else Decision.model_validate_json(decision),
            )
            for thread_id, path, approval_id, args_hash, decision in rows
        ]


def _json(value: JsonValue) -> str:
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


class SQLiteAttemptStore(_Store, AttemptStore):
    """A counter per run scope, bumped atomically as each durable step's first action."""

    SCHEMA = (
        "CREATE TABLE IF NOT EXISTS attempts (thread_id TEXT, run_id TEXT, path TEXT,"
        " attempt INTEGER NOT NULL, PRIMARY KEY (thread_id, run_id, path))",
    )

    def increment(self, scope: RunScope) -> int:
        with self._db() as db:
            row = db.execute(
                "INSERT INTO attempts VALUES (?, ?, ?, 1) ON CONFLICT DO UPDATE"
                " SET attempt = attempt + 1 RETURNING attempt",
                _scope_key(scope),
            ).fetchone()
        return row[0]


class SQLiteThreadLock(ThreadLock):
    """ADR 0012's `flock` per thread, plus a token row per thread (C6, ADR 0050)."""

    def __init__(self, path: Path):
        raise NotImplementedError("#98: SQLiteThreadLock")


class SQLiteStampLog(_Store, StampLog):
    """The LangGraph host's stamp log (#80), moved out of runtimes/langgraph.py.

    Also keeps the `waiting` paths a clean pause saves.
    """

    def __init__(self, path: Path):
        raise NotImplementedError("#97: SQLiteStampLog")

    def paused(self, thread_id: str, waiting: Sequence[tuple[str, ...]]) -> None:
        raise NotImplementedError("#97: SQLiteStampLog.paused")

    def waiting(self, thread_id: str) -> list[tuple[str, ...]]:
        raise NotImplementedError("#97: SQLiteStampLog.waiting")


class SQLiteSegmentStore(_Store, SegmentStore):
    """The LangGraph host's segments, moved out of runtimes/langgraph.py."""

    def __init__(self, path: Path):
        raise NotImplementedError("#97: SQLiteSegmentStore")


class SQLiteAnswerStore(_Store, AnswerStore):
    """The LangGraph host's delivered answers, moved out of runtimes/langgraph.py."""

    def __init__(self, path: Path):
        raise NotImplementedError("#97: SQLiteAnswerStore")
