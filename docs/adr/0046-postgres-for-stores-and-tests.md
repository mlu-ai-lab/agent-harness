# 0046 · Postgres for every store, tested in Docker; SQLite stays

Status: proposed for Mi's review in the M1b spec PR, 2026-12-10 (M1b grilling)

- Every store (ledger, approvals, pins, attempts, outbox, recordings, run records, the LangGraph host's stamp log, segments and answers) gets a Postgres implementation in `ports/postgres.py`, in the same database as LangGraph's Postgres checkpoints. Reason: invariant 1 keeps `contract/` on pydantic and the standard library, so the one `psycopg` module is a port; the M0 interface already put it there.
- `runtimes/langgraph.py` keeps no SQL of its own: each table it keeps today is a store protocol in `contract/` with a SQLite and a Postgres implementation. Reason: G2 allows one `psycopg` module, and the host's tables need both backends.
- Tests run Postgres in Docker (`just postgres`, one pinned image), with one fresh schema per test. CI uses GitHub's Postgres service container on the same image. Reason: a schema per test isolates parallel tests and worktrees in one server, with no database per worktree to create.
- SQLite stays for unit tests and local runs, and is still the default (`<home>/harness.sqlite`). A `postgresql://` URL as `database` selects Postgres for every store and the checkpointer. Reason: a local run needs no server, and one switch can't mix backends.
- Every store runs the same contract tests (DB1–DB8) on both backends, and the crash catalogue runs on both. Reason: one suite proves the two implementations keep the same promises.
- The outbox assigns sequence numbers in commit order on Postgres. Reason: a Postgres sequence can commit out of order, and a reader tailing `after=N` would miss the late commit.
- Without `TEST_DATABASE_URL` the Postgres cases skip locally with a reason naming `just postgres`; CI always sets it, so they never skip there. Reason: `just check` stays runnable without Docker, and CI is the bar.
- `scripts/worktree-db.sh` and its `orca.yaml` line are no longer needed; the Postgres ticket removes them. Reason: a schema per test replaces a database per worktree.
- Each store creates its tables if they are missing, as the SQLite stores do. Schema migrations for production come with M2. Reason: M1b has no deployed database to migrate.

Open edges: schema migrations for production stores (M2).
