"""Schema migrations (#92, ADR 0085): numbered plain-SQL changes and a version table.

The pattern is LangGraph's checkpointer's: every store's schema is a list of
`Migration`s, numbered from 1, and `harness_migrations(v)` records each one
applied. `migrate` applies every change above the highest recorded `v`, each in
its own transaction with its row, under the schema lock, so two processes that
start at once apply each change once. Today's `CREATE TABLE IF NOT EXISTS`
statements and ADR 0080's added columns are the first changes, so a database an
earlier commit created migrates like any other.

`migrate` takes either backend's connection and imports neither driver beyond
the standard library's `sqlite3`: a psycopg connection is used through the
methods it shares with every psycopg 3 connection (ADR 0102).
"""

import hashlib
import json
import sqlite3
import time
from collections.abc import Generator, Mapping, Sequence
from contextlib import contextmanager
from typing import Any

from pydantic import BaseModel

# The schema-wide Postgres advisory lock that one-off setup runs under: these
# migrations, and LangGraph's `PostgresSaver.setup()` (ADR 0057).
SCHEMA_SETUP = "schema setup"

_TABLE = "CREATE TABLE IF NOT EXISTS harness_migrations (v INTEGER PRIMARY KEY)"


class Migration(BaseModel):
    v: int  # 1, 2, 3, ... with no gaps
    sql: str  # one statement


def migrate(connection: object, migrations: Sequence[Migration]) -> int:
    """Apply every change above `harness_migrations`' highest `v`; returns the
    version the database is at. `connection`: an autocommit connection,
    `contract.sqlite.connect(path)` or psycopg's with `autocommit=True`.

    A database already at or above the last change is only read: no lock, no
    write. A change that fails rolls back with its row and raises the driver's
    error; the changes before it stay applied.
    """
    if [m.v for m in migrations] != list(range(1, len(migrations) + 1)):
        raise ValueError("Migrations must be numbered 1, 2, 3, ... in order")
    db: Any = connection
    sqlite = isinstance(connection, sqlite3.Connection)
    current = _version(db, sqlite)
    if current >= len(migrations):
        return current
    with _schema_lock(db, sqlite):
        for change in migrations[current:]:
            with _transaction(db, sqlite):
                db.execute(_TABLE)
                current = _version(db, sqlite)
                if change.v > current:
                    _apply(db, sqlite, change)
                    current = change.v
    return current


def version(connection: object) -> int:
    """The version the database is at, only read: 0 with no version table."""
    return _version(connection, isinstance(connection, sqlite3.Connection))


def _version(db: Any, sqlite: bool) -> int:
    """The highest version recorded; 0 with no version table yet."""
    found = (
        "SELECT count(*) FROM sqlite_master WHERE type = 'table'"
        " AND name = 'harness_migrations'"
        if sqlite
        else "SELECT count(*) FROM pg_tables WHERE schemaname = current_schema()"
        " AND tablename = 'harness_migrations'"
    )
    if not _one(db.execute(found).fetchone()):
        return 0
    return int(
        _one(db.execute("SELECT max(v) FROM harness_migrations").fetchone()) or 0
    )


def _apply(db: Any, sqlite: bool, change: Migration) -> None:
    try:
        db.execute(change.sql)
    except sqlite3.OperationalError as error:
        # SQLite has no ADD COLUMN IF NOT EXISTS: a column a database made
        # before the version table already has counts as added, as LangGraph's
        # SqliteSaver counts its own. Postgres changes say IF NOT EXISTS.
        added = "ADD COLUMN" in change.sql.upper()
        if not added or "duplicate column name" not in str(error):
            raise
    db.execute(
        f"INSERT INTO harness_migrations (v) VALUES ({'?' if sqlite else '%s'})",
        (change.v,),
    )


def _one(row: object) -> Any:
    """The one value of a one-column row: a tuple, or a psycopg dict row."""
    if isinstance(row, Mapping):
        return next(iter(row.values()))
    assert isinstance(row, Sequence)  # a query of one expression returns one row
    return row[0]


@contextmanager
def _transaction(db: Any, sqlite: bool) -> Generator[None]:
    if not sqlite:
        with db.transaction():
            yield
        return
    # SQLite: one writer at a time from BEGIN IMMEDIATE on, so the version read
    # inside the transaction is the one the change lands on.
    db.execute("BEGIN IMMEDIATE")
    try:
        yield
        db.execute("COMMIT")
    except BaseException:
        if db.in_transaction:
            db.execute("ROLLBACK")
        raise


@contextmanager
def _schema_lock(db: Any, sqlite: bool) -> Generator[None]:
    """Postgres: the session advisory lock `SCHEMA_SETUP` in the connection's
    schema, polled as `ports.postgres.one_at_a_time` polls it (ADR 0057).
    SQLite: nothing more than each change's `BEGIN IMMEDIATE`."""
    if sqlite:
        yield
        return
    key = advisory_key(
        _one(db.execute("SELECT current_schema()").fetchone()), "once", SCHEMA_SETUP
    )
    while not _one(db.execute("SELECT pg_try_advisory_lock(%s)", (key,)).fetchone()):
        time.sleep(0.02)
    try:
        yield
    finally:
        # Released before the connection is reused or closed (ADR 0057); a
        # connection already lost has dropped it.
        if not (db.closed or db.broken):
            db.execute("SELECT pg_advisory_unlock(%s)", (key,))


def advisory_key(schema: object, kind: str, name: str) -> int:
    """A signed 64-bit Postgres advisory lock key for `name` of `kind` in `schema`."""
    digest = hashlib.sha256(json.dumps([kind, schema, name]).encode()).digest()
    return int.from_bytes(digest[:8], "big", signed=True)
