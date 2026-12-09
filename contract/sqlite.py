import json
import sqlite3
import time
from contextlib import closing
from pathlib import Path

from contract.approvals import ApprovalStore
from contract.attempts import AttemptStore
from contract.ledger import LedgerEntry, LedgerStore
from contract.outbox import OutboxStore
from contract.pinning import PinStore
from kernel.brain import Pins
from kernel.effects import EffectResult
from kernel.ids import RunScope


class SQLiteApprovalStore(ApprovalStore):
    def __init__(self, path: Path):
        raise NotImplementedError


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
    def __init__(self, path: Path):
        raise NotImplementedError


class SQLiteLedgerStore(LedgerStore):
    """One row per idempotency key; `result` is the EffectResult JSON once done."""

    def __init__(self, path: Path):
        self.path = path
        with closing(_connect(path)) as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS ledger (key TEXT PRIMARY KEY,"
                " status TEXT NOT NULL, result TEXT,"
                " CHECK ((status = 'started' AND result IS NULL)"
                " OR (status = 'done' AND result IS NOT NULL)))"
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
