import json
import sqlite3
import time
from contextlib import closing
from pathlib import Path

from pydantic import JsonValue

from contract.approvals import ApprovalStore
from contract.attempts import AttemptStore
from contract.ledger import LedgerEntry, LedgerIndex, LedgerRecord, LedgerStore
from contract.outbox import OutboxStore
from contract.pinning import PinStore
from kernel.brain import Pins
from kernel.effects import Decision, EffectResult
from kernel.ids import RunScope


class SQLiteApprovalStore(ApprovalStore):
    """One decision per run scope; the first one recorded is kept and never rewritten.

    The scope is the whole key, so a decision from another thread, run or effect
    path is never found; `args_hash` is kept so a reader can check the arguments.
    """

    def __init__(self, path: Path):
        self.path = path
        with closing(_connect(path)) as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS approvals (thread_id TEXT NOT NULL,"
                " run_id TEXT NOT NULL, path TEXT NOT NULL,"
                " args_hash TEXT NOT NULL,"
                " approved INTEGER NOT NULL CHECK (approved IN (0, 1)),"
                " approver TEXT NOT NULL, message TEXT,"
                " PRIMARY KEY (thread_id, run_id, path))"
            )

    def get(self, scope: RunScope) -> Decision | None:
        with closing(_connect(self.path)) as db:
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
        with closing(_connect(self.path)) as db:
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


def _connect(path: Path) -> sqlite3.Connection:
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


class SQLitePinStore(PinStore):
    """Pins by run scope; the first pin written for a scope is kept."""

    def __init__(self, path: Path):
        self.path = path
        with closing(_connect(path)) as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS pins (thread_id TEXT, run_id TEXT, path TEXT,"
                " pins TEXT NOT NULL, PRIMARY KEY (thread_id, run_id, path))"
            )

    def get(self, scope: RunScope) -> Pins | None:
        with closing(_connect(self.path)) as db:
            row = db.execute(
                "SELECT pins FROM pins WHERE thread_id=? AND run_id=? AND path=?",
                _scope_key(scope),
            ).fetchone()
        return None if row is None else Pins.model_validate_json(row[0])

    def put(self, scope: RunScope, pins: Pins) -> None:
        with closing(_connect(self.path)) as db:
            db.execute(
                "INSERT OR IGNORE INTO pins VALUES (?, ?, ?, ?)",
                (*_scope_key(scope), pins.model_dump_json()),
            )


class SQLiteOutboxStore(OutboxStore):
    """`outbox(seq, key, event)`: one row per key, numbered densely in commit order.

    `append` looks the key up and inserts it in one write transaction, so a
    duplicate never reaches the insert: SQLite's AUTOINCREMENT would consume a
    number on a conflicting insert, leaving a gap a tailing reader would wait on.
    AUTOINCREMENT still keeps a number from ever being reused. SQLite has one
    writer at a time, so numbers commit in order and a reader never sees n + 1
    before n.
    """

    def __init__(self, path: Path):
        self.path = path
        with closing(_connect(path)) as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS outbox"
                " (seq INTEGER PRIMARY KEY AUTOINCREMENT,"
                " key TEXT NOT NULL UNIQUE, event TEXT NOT NULL)"
            )

    def append(self, key: str, event: dict[str, JsonValue]) -> int:
        encoded = json.dumps(
            event, separators=(",", ":"), ensure_ascii=False, allow_nan=False
        )
        with closing(_connect(self.path)) as db:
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
        with closing(_connect(self.path)) as db:
            rows = db.execute(
                "SELECT event FROM outbox WHERE seq > ? ORDER BY seq", (after,)
            ).fetchall()
        return [json.loads(event) for (event,) in rows]


class SQLiteLedgerStore(LedgerStore, LedgerIndex):
    """One row per idempotency key; `result` is the EffectResult JSON once done.

    `ledger_scopes` remembers the run scope and tool behind each key, so `under`
    can list a run's entries by path prefix; the key itself stays the C1 hash.
    """

    def __init__(self, path: Path):
        self.path = path
        with closing(_connect(path)) as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS ledger (key TEXT PRIMARY KEY,"
                " status TEXT NOT NULL, result TEXT,"
                " CHECK ((status = 'started' AND result IS NULL)"
                " OR (status = 'done' AND result IS NOT NULL)))"
            )
            db.execute(
                "CREATE TABLE IF NOT EXISTS ledger_scopes (key TEXT PRIMARY KEY,"
                " thread_id TEXT NOT NULL, run_id TEXT NOT NULL, path TEXT NOT NULL,"
                " tool TEXT NOT NULL)"
            )
            db.execute(
                "CREATE INDEX IF NOT EXISTS ledger_scopes_run"
                " ON ledger_scopes (thread_id, run_id)"
            )

    def get(self, key: str) -> LedgerEntry | None:
        with closing(_connect(self.path)) as db:
            row = db.execute(
                "SELECT status, result FROM ledger WHERE key=?", (key,)
            ).fetchone()
        if row is None:
            return None
        result = None if row[1] is None else EffectResult.model_validate_json(row[1])
        return LedgerEntry(status=row[0], result=result)

    def start(self, key: str) -> None:
        with closing(_connect(self.path)) as db:
            try:
                db.execute("INSERT INTO ledger VALUES (?, 'started', NULL)", (key,))
            except sqlite3.IntegrityError:
                raise KeyError(key) from None

    def finish(self, key: str, result: EffectResult) -> None:
        with closing(_connect(self.path)) as db:
            db.execute(
                "UPDATE ledger SET status='done', result=? WHERE key=? AND status='started'",
                (result.model_dump_json(exclude={"status"}), key),
            )

    def clear(self, key: str) -> None:
        with closing(_connect(self.path)) as db:
            db.execute("DELETE FROM ledger WHERE key=? AND status='started'", (key,))

    def record(self, key: str, scope: RunScope, tool: str) -> None:
        with closing(_connect(self.path)) as db:
            db.execute(
                "INSERT OR IGNORE INTO ledger_scopes VALUES (?, ?, ?, ?, ?)",
                (key, *_scope_key(scope), tool),
            )

    def under(self, scope: RunScope) -> list[LedgerRecord]:
        with closing(_connect(self.path)) as db:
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
                LedgerRecord(
                    path=entry_path,
                    tool=tool,
                    entry=LedgerEntry(
                        status=status,
                        result=None
                        if result is None
                        else EffectResult.model_validate_json(result),
                    ),
                )
            )
        return sorted(records, key=lambda record: record.path)


class SQLiteAttemptStore(AttemptStore):
    """A counter per run scope, bumped atomically as each durable step's first action."""

    def __init__(self, path: Path):
        self.path = path
        with closing(_connect(path)) as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS attempts (thread_id TEXT, run_id TEXT, path TEXT,"
                " attempt INTEGER NOT NULL, PRIMARY KEY (thread_id, run_id, path))"
            )

    def increment(self, scope: RunScope) -> int:
        with closing(_connect(self.path)) as db:
            row = db.execute(
                "INSERT INTO attempts VALUES (?, ?, ?, 1) ON CONFLICT DO UPDATE"
                " SET attempt = attempt + 1 RETURNING attempt",
                _scope_key(scope),
            ).fetchone()
        return row[0]
