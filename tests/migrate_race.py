"""DB9's racer (M2a, #92): `python -m tests.migrate_race <database> <start_at>`
waits until `start_at` (a wall-clock time), then migrates `database` (a SQLite
file or a postgresql:// URL) to every store's migrations plus two probe changes,
and prints the version `migrate` returns as JSON."""

import json
import sys
import time
from pathlib import Path


def probes(after: int):
    from contract.migrations import Migration

    # Applied twice, the first fails (no IF NOT EXISTS) and the second adds a row.
    return [
        Migration(v=after + 1, sql="CREATE TABLE migration_probe (n INTEGER)"),
        Migration(v=after + 2, sql="INSERT INTO migration_probe VALUES (1)"),
    ]


def migrate_all(database: str, *, extra: bool) -> int:
    from contract.migrations import migrate

    if database.startswith("postgresql://"):
        import psycopg

        from ports.postgres import migrations

        changes = migrations()
        changes += probes(max(m.v for m in changes)) if extra else []
        with psycopg.connect(database, autocommit=True) as db:
            return migrate(db, changes)
    from contract.sqlite import connect, migrations

    changes = migrations()
    changes += probes(max(m.v for m in changes)) if extra else []
    db = connect(Path(database))
    try:
        return migrate(db, changes)
    finally:
        db.close()


if __name__ == "__main__":
    database, start_at = sys.argv[1], float(sys.argv[2])
    time.sleep(max(0.0, start_at - time.time()))
    try:
        print(json.dumps({"version": migrate_all(database, extra=True)}))
    except NotImplementedError as error:
        print(json.dumps({"stub": "NotImplementedError", "message": str(error)}))
