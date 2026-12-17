"""Schema migrations (#92, ADR 0085): numbered plain-SQL changes and a version table.

The pattern is LangGraph's checkpointer's: every store's schema is a list of
`Migration`s, numbered from 1, and `harness_migrations(v)` records each one
applied. `migrate` applies every change above the highest recorded `v`, each in
its own transaction with its row, under the schema lock, so two processes that
start at once apply each change once. Today's `CREATE TABLE IF NOT EXISTS`
statements and ADR 0080's added columns are the first changes, so a database an
earlier commit created migrates like any other.
"""

from collections.abc import Sequence

from pydantic import BaseModel


class Migration(BaseModel):
    v: int  # 1, 2, 3, ... with no gaps
    sql: str  # one statement


def migrate(connection: object, migrations: Sequence[Migration]) -> int:
    """Apply every change above `harness_migrations`' highest `v`; returns the
    version the database is at. `connection`: an autocommit connection,
    `contract.sqlite.connect(path)` or psycopg's with `autocommit=True`."""
    raise NotImplementedError("#92: migrate")
