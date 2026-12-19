"""`migrate` and each backend's migrations, beyond DB9 (#92, ADR 0085)."""

import pytest

import contract.sqlite as sqlite_stores
from contract.migrations import Migration, migrate
from contract.sqlite import connect
from tests.server import tables
from tests.support import postgres_schema

THINGS = [
    Migration(v=1, sql="CREATE TABLE things (id TEXT PRIMARY KEY)"),
    Migration(v=2, sql="ALTER TABLE things ADD COLUMN note TEXT"),
]


def recorded(db) -> list[int]:
    return [v for (v,) in db.execute("SELECT v FROM harness_migrations ORDER BY v")]


@pytest.fixture
def db(tmp_path):
    db = connect(tmp_path / "plain.sqlite")
    yield db
    db.close()


def test_an_empty_list_leaves_the_database_at_version_0(db):
    assert migrate(db, []) == 0


@pytest.mark.parametrize(
    "versions", [[2], [1, 3], [2, 1], [1, 1]], ids=["from-2", "gap", "order", "twice"]
)
def test_changes_must_be_numbered_from_1_in_order_with_no_gaps(db, versions):
    changes = [Migration(v=v, sql="SELECT 1") for v in versions]
    with pytest.raises(ValueError, match="numbered"):
        migrate(db, changes)


def test_a_database_ahead_of_the_list_is_left_alone(db):
    assert migrate(db, THINGS) == 2
    assert migrate(db, THINGS[:1]) == 2
    assert recorded(db) == [1, 2]


def test_on_sqlite_adding_a_column_that_is_there_counts_as_applied(db):
    # SQLite has no ADD COLUMN IF NOT EXISTS: LangGraph's SqliteSaver's rule.
    db.execute("CREATE TABLE things (id TEXT PRIMARY KEY, note TEXT)")
    first = Migration(
        v=1, sql="CREATE TABLE IF NOT EXISTS things (id TEXT PRIMARY KEY)"
    )
    assert migrate(db, [first, THINGS[1]]) == 2
    assert recorded(db) == [1, 2]


def test_on_sqlite_only_an_added_column_may_already_exist(db):
    twice = [Migration(v=1, sql="CREATE TABLE things (id TEXT, id TEXT)")]
    with pytest.raises(Exception, match="duplicate column"):
        migrate(db, twice)
    assert migrate(db, []) == 0


def test_migrate_leaves_no_transaction_open(db):
    migrate(db, THINGS)
    assert not db.in_transaction


def test_migrations_returns_a_new_list_each_call():
    first = sqlite_stores.migrations()
    first.append(Migration(v=len(first) + 1, sql="SELECT 1"))
    assert len(sqlite_stores.migrations()) == len(first) - 1


def test_a_database_from_before_adr_0080_gains_its_columns(tmp_path):
    """recorded_runs.context and recorded_asks.stale came after their tables."""
    path = tmp_path / "old.sqlite"
    db = connect(path)
    try:
        # ADR 0102 froze the original SQLite schema as migrations 1–17.
        # Execute it without a version table, as an older release would have.
        for change in sqlite_stores.migrations()[:17]:
            db.execute(change.sql)
        db.execute(
            "INSERT INTO outbox (key, event) VALUES (?, ?)",
            ('["legacy","r","end"]', '{"type":"RUN_FINISHED","result":{}}'),
        )
    finally:
        db.close()
    assert "context" not in dict(tables(path)["recorded_runs"])
    assert "at" not in dict(tables(path)["outbox"])
    sqlite_stores.SQLiteRecordingStore(path)
    assert "context" in dict(tables(path)["recorded_runs"])
    assert "stale" in dict(tables(path)["recorded_asks"])
    [ended] = sqlite_stores.SQLiteRetentionStore(path).ended_before(float("inf"))
    assert (ended.thread_id, ended.run_id) == ("legacy", "r")


def test_every_sqlite_change_is_one_statement():
    import sqlite3

    for change in sqlite_stores.migrations():
        assert sqlite3.complete_statement(change.sql + ";"), change.v
        assert ";" not in change.sql.rstrip(";"), change.v


def test_postgres_migrate_reads_through_a_dict_row_connection():
    """LangGraph's saver connection returns dict rows; migrate reads either."""
    import psycopg
    from psycopg.rows import dict_row

    from ports.postgres import migrations

    with (
        postgres_schema() as url,
        psycopg.connect(url, autocommit=True, row_factory=dict_row) as db,
    ):
        newest = len(migrations())
        assert migrate(db, migrations()) == newest
        assert migrate(db, migrations()) == newest


def test_postgres_a_failing_change_is_rolled_back_with_its_row():
    import psycopg

    with postgres_schema() as url, psycopg.connect(url, autocommit=True) as db:
        assert migrate(db, THINGS) == 2
        broken = [*THINGS, Migration(v=3, sql="ALTER TABLE nowhere ADD x TEXT")]
        with pytest.raises(psycopg.Error):
            migrate(db, broken)
        assert recorded(db) == [1, 2]
        assert migrate(db, THINGS) == 2


@pytest.mark.parametrize("backend", ["sqlite", "postgres"])
def test_every_store_schema_statement_is_a_migration(backend):
    """A store's `SCHEMA` is only created through `migrations()`: a class that
    declares one the list misses would never get its tables."""
    import ports.postgres as postgres_stores

    module = postgres_stores if backend == "postgres" else sqlite_stores
    changes = {m.sql for m in module.migrations()}
    for cls in vars(module).values():
        if isinstance(cls, type) and issubclass(cls, module._Store):
            missing = [s for s in cls.SCHEMA if s not in changes]
            assert not missing, f"{cls.__name__}: put new tables in _LATER"
