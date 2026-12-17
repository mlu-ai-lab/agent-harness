# 0102 · Migrations as built: LangGraph's list and version table, one statement per change

Status: proposed for Mi's review in the #92 PR, 2026-12-17

What LangGraph does, read at the pinned versions: `langgraph-checkpoint-postgres` 3.2.1 keeps `MIGRATIONS`, a list of SQL strings whose position is the version; `setup()` runs entry 0 (`CREATE TABLE IF NOT EXISTS checkpoint_migrations (v INTEGER PRIMARY KEY)`), reads the highest `v`, then runs each later entry and inserts its `v`, on one autocommit connection, with no lock and no transaction around a change and its row. `langgraph-checkpoint-sqlite` 3.1.2 has no version table: `CREATE TABLE IF NOT EXISTS` plus one `ALTER TABLE ... ADD COLUMN` whose "duplicate column name" error it ignores. ADR 0085's assumption holds; the differences below are ours.

- Each backend's changes are one statement each, numbered from 1 by position (`contract.sqlite.migrations()`, `ports.postgres.migrations()`); the version table is `harness_migrations(v INTEGER PRIMARY KEY)`, created by `migrate`, not by change 1. Reason: ADR 0098's `Migration.sql` is one statement, and SQLite runs one per `execute`; so "today's tables become change 1" is changes 1–17 (SQLite) and 1–18 (Postgres), each store's `SCHEMA` in one order, then ADR 0080's two columns and F5's `run_files` (#195, merged while this ticket ran) as the first later changes.
- A store's `SCHEMA` stays beside its class, frozen; anything later is appended to the backend's `_LATER`. Reason: the smallest change to two files other M2a tickets edit, and a later ticket adds a change in one place.
- Each change and its row are one transaction (`BEGIN IMMEDIATE` on SQLite, `transaction()` on Postgres) that re-reads the version first. Reason: LangGraph's autocommit loop leaves a change applied without its row after a kill; ours rolls both back, and two processes apply each change once.
- On Postgres `migrate` holds the session advisory lock that `PostgresSaver.setup()` runs under (renamed `SCHEMA_SETUP`, "schema setup"), polled with `pg_try_advisory_lock`; the key derivation moved to `contract.migrations.advisory_key`, which `ports/postgres.py` uses. Reason: ADR 0057's lock and its no-deadlock polling, shared, and `contract/` can't import `ports/`.
- A database already at the last version is only read: no lock, no write. Reason: every store open migrates, and most opens find nothing to do.
- On SQLite, an `ADD COLUMN` change on a column already there counts as applied, as LangGraph's SqliteSaver does; Postgres changes say `ADD COLUMN IF NOT EXISTS`. Reason: a database made after ADR 0080 but before the version table has the columns, and SQLite has no `IF NOT EXISTS` for them.
- `migrate` takes either driver's connection and imports only `sqlite3`: a psycopg connection is used through `execute`, `transaction()`, `closed` and `broken`, and its rows read as tuples or dicts. Reason: `contract/` imports no psycopg, and LangGraph's saver connections return dict rows.
- A database ahead of the list is left alone and its version returned. Reason: an older process opening a newer database shouldn't fail or undo anything; LangGraph does the same.

Open edges: none.
