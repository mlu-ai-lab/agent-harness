# 0054 · The Postgres stores keep the SQLite stores' promises the same way

Status: proposed for Mi's review in the PR for #96, 2026-12-10

- The outbox numbers a new row `MAX(seq) + 1` inside one transaction that first takes `LOCK TABLE outbox IN EXCLUSIVE MODE`; no sequence. Reason: the lock admits one append at a time and lets reads through, so n + 1 never commits before n and a duplicate takes no number. That is the write lock `Outbox.tla` already models for SQLite's `BEGIN IMMEDIATE`, so the `outbox` check covers both stores unchanged.
- Rejected: a sequence with a reader that waits for gaps. Reason: a rolled-back append leaves a gap no one will fill, so the reader needs a timeout, and the model would need a new reader to check.
- Each operation opens its own short-lived connection in autocommit mode, as the SQLite stores do (ADR 0009); no pool. Reason: a store is built freely and holds nothing open, so a test or host never has to close one.
- Rows keep the SQLite encodings: paths as JSON text, results and pins as JSON text, ledger rows under the same `CHECK`. Reason: one encoding for both backends, and the shared helpers in `contract/sqlite.py` stay the only copy.
- The recordings' thread and path columns sort with `COLLATE "C"`. Reason: SQLite compares text byte by byte, and a server with an `en_US` collation orders paths differently (`Agent:0.0` after `agent:0.0`), so `run()` would list a run in another order.
- Run cost caps are `DOUBLE PRECISION`. Reason: Postgres `REAL` is four bytes and would read a cap of 0.123456789 back as 0.12345679.
- A store that loses the race to create a table in a new schema runs the same `CREATE ... IF NOT EXISTS` once more. Reason: two first opens can both miss the table in the catalogue; the loser's retry sees the winner's committed table.

Open edges: a connection pool for a long-lived server (#110).
