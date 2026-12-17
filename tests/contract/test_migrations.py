"""DB9 (M2a, #92): schema migrations on SQLite and Postgres, every store (ADR 0085).

Numbered plain-SQL changes and `harness_migrations(v)`, as LangGraph's
checkpointer keeps its own. `previous_schema` is every store's tables as the
last release made them, with one run's rows (tests/contract/schemas/previous).
"""

import json
import subprocess
import sys
import time

import pytest

import contract.sqlite as sqlite_stores
import ports.postgres as postgres_stores
from contract.migrations import migrate
from runtimes.wiring import Backend
from tests.migrate_race import migrate_all
from tests.server import load_previous, rows, tables
from tests.support import ROOT, backends, stub_xfail

STORES = (
    "LedgerStore",
    "ApprovalStore",
    "PinStore",
    "AttemptStore",
    "OutboxStore",
    "RecordingStore",
    "StampLog",
    "SegmentStore",
    "AnswerStore",
    "CallMarks",
    "ThreadLock",
    "InboxStore",
    "AuditLog",
)


def module(backend):
    return postgres_stores if backend == "postgres" else sqlite_stores


def latest(backend) -> int:
    changes = module(backend).migrations()
    versions = [m.v for m in changes]
    assert versions == list(range(1, len(versions) + 1)), "numbered from 1, no gaps"
    return versions[-1]


def database(tmp_path, tmp_stores, name="fresh.sqlite"):
    return tmp_stores.database if tmp_stores.backend == "postgres" else tmp_path / name


def open_every_store(backend, where):
    prefix = "Postgres" if backend == "postgres" else "SQLite"
    for name in STORES:
        getattr(module(backend), prefix + name)(where)


def applied(where) -> list[int]:
    return sorted(int(v) for (v,) in rows(where, "harness_migrations", ["v"]))


def by_table(where) -> dict[str, set[tuple[str, str]]]:
    """Columns as a set per table: a column added later sits last, which is fine."""
    return {t: {(c, k.lower()) for c, k in cols} for t, cols in tables(where).items()}


def run_migrate(backend, where) -> int:
    return migrate_all(str(where), extra=False)


@stub_xfail("#92")
@pytest.mark.parametrize("tmp_stores", backends(None), indirect=True)
def test_DB9_a_fresh_database_migrates_to_the_latest_version(tmp_path, tmp_stores):
    backend = tmp_stores.backend
    newest = latest(backend)
    where = database(tmp_path, tmp_stores)
    assert run_migrate(backend, where) == newest
    assert applied(where) == list(range(1, newest + 1))
    made = by_table(where)
    previous = load_previous("sqlite", tmp_path / "previous.sqlite").tables
    assert set(previous) <= set(made), "every table the last release had"

    # Every store opening a fresh database gets the same tables and versions.
    if backend == "postgres":
        return  # one fresh schema per test: the SQLite leg covers opening
    other = tmp_path / "opened.sqlite"
    open_every_store(backend, other)
    assert applied(other) == list(range(1, newest + 1))
    assert by_table(other) == made


@stub_xfail("#92")
@pytest.mark.parametrize("tmp_stores", backends(None), indirect=True)
def test_DB9_the_previous_schema_migrates_keeping_every_row(
    tmp_path, tmp_stores, previous_schema
):
    backend = tmp_stores.backend
    newest = latest(backend)
    old_tables = previous_schema.tables
    old_rows = previous_schema.rows()

    assert run_migrate(backend, previous_schema.database) == newest
    assert applied(previous_schema.database) == list(range(1, newest + 1))

    fresh = tmp_path / "reference.sqlite"
    if backend == "postgres":
        # A second fresh schema to compare with.
        from tests.support import postgres_schema

        with postgres_schema() as url:
            run_migrate(backend, url)
            reference = by_table(url)
    else:
        run_migrate(backend, fresh)
        reference = by_table(fresh)
    migrated = by_table(previous_schema.database)
    assert migrated == reference, "the same tables as a fresh database"

    for table, columns in old_tables.items():
        names = [c for c, _ in columns]
        assert rows(previous_schema.database, table, names) == old_rows[table], table

    # And the stores read them.
    stores = Backend(previous_schema.database)
    assert len(stores.outbox.read(0)) == len(old_rows["outbox"])
    [(key, *_)] = old_rows["ledger"]
    entry = stores.ledger.get(key)
    assert entry is not None and entry.status == "done"


@stub_xfail("#92")
@pytest.mark.parametrize("tmp_stores", backends(None), indirect=True)
def test_DB9_migrating_again_changes_nothing(tmp_path, tmp_stores):
    backend = tmp_stores.backend
    newest = latest(backend)
    where = database(tmp_path, tmp_stores)
    run_migrate(backend, where)
    schema = by_table(where)
    recorded = rows(where, "harness_migrations")
    assert run_migrate(backend, where) == newest
    assert by_table(where) == schema
    assert rows(where, "harness_migrations") == recorded


@stub_xfail("#92")
@pytest.mark.parametrize("tmp_stores", backends(None), indirect=True)
def test_DB9_two_processes_starting_at_once_apply_each_change_once(
    tmp_path, tmp_stores
):
    backend = tmp_stores.backend
    newest = latest(backend)
    where = database(tmp_path, tmp_stores)
    start_at = time.time() + 2
    racers = [
        subprocess.Popen(
            [sys.executable, "-m", "tests.migrate_race", str(where), str(start_at)],
            cwd=ROOT,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        for _ in range(2)
    ]
    outputs = [racer.communicate(timeout=120) for racer in racers]
    for racer, (out, err) in zip(racers, outputs, strict=True):
        assert racer.returncode == 0, err
        answer = json.loads(out.splitlines()[-1])
        if answer.get("stub"):
            raise NotImplementedError(answer["message"])
        assert answer["version"] == newest + 2
    assert applied(where) == list(range(1, newest + 3)), "each version recorded once"
    assert rows(where, "migration_probe") == [("1",)], "each change applied once"


@stub_xfail("#92")
def test_DB9_migrate_takes_any_list_of_numbered_changes(tmp_path):
    from contract.migrations import Migration
    from contract.sqlite import connect

    latest("sqlite")
    db = connect(tmp_path / "plain.sqlite")
    try:
        changes = [
            Migration(v=1, sql="CREATE TABLE things (id TEXT PRIMARY KEY)"),
            Migration(v=2, sql="ALTER TABLE things ADD COLUMN note TEXT"),
        ]
        assert migrate(db, changes[:1]) == 1
        db.execute("INSERT INTO things VALUES ('a')")
        assert migrate(db, changes) == 2
        assert db.execute("SELECT id, note FROM things").fetchall() == [("a", None)]
        assert migrate(db, changes) == 2
        broken = [*changes, Migration(v=3, sql="ALTER TABLE nowhere ADD COLUMN x TEXT")]
        with pytest.raises(Exception):  # noqa: B017 - the driver's own error
            migrate(db, broken)
        # A change that fails is rolled back with its row: still at version 2.
        assert [
            v for (v,) in db.execute("SELECT v FROM harness_migrations ORDER BY v")
        ] == [1, 2]
    finally:
        db.close()
