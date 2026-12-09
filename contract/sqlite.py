import json
import sqlite3
from contextlib import closing
from pathlib import Path

from contract.approvals import ApprovalStore
from contract.attempts import AttemptStore
from contract.ledger import LedgerStore
from contract.outbox import OutboxStore
from contract.pinning import PinStore
from kernel.brain import Pins
from kernel.ids import RunScope


class SQLiteLedgerStore(LedgerStore):
    def __init__(self, path: Path):
        raise NotImplementedError


class SQLiteApprovalStore(ApprovalStore):
    def __init__(self, path: Path):
        raise NotImplementedError


def _connect(path: Path) -> sqlite3.Connection:
    db = sqlite3.connect(path, timeout=30, isolation_level=None)
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("PRAGMA busy_timeout=30000")
    return db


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


class SQLiteAttemptStore(AttemptStore):
    def __init__(self, path: Path):
        raise NotImplementedError
