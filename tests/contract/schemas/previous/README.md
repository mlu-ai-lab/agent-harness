# The previous release's schema (`previous_schema`, DB9)

No release is tagged yet, so "the last release" is origin/main at 6c1eb88 (the M2
spec merge, 17 Dec 2026): every store's tables as its `SCHEMA` and `ADDED`
statements create them, without LangGraph's own checkpoint tables (its
checkpointer migrates them itself, ADR 0085).

Each file was made by running one scripted LangGraph run through `Harness` at that
commit (a pinned skill, a lookup and an approved publish, capped, on thread
`previous-thread`),
then dumping the database: `sqlite3`'s `iterdump` for `sqlite.sql`, and
`pg_dump --inserts --no-owner` of the test schema, schema name stripped, for
`postgres.sql`. The rows are the run's, so every store has at least one.

Protected test data: never edit it. When a release is tagged, the next migration
ticket adds that release's dump beside these.
