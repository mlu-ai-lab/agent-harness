# 0101 · How the stores, the thread lock and LangGraph share one Postgres pool

Status: proposed for Mi's review in the #110 PR, 2026-12-17

ADR 0085 decided one `psycopg-pool` pool per server. This records how #110 wires it.

- `ports.postgres.open_pool(url, *, max_size=16)` opens the pool: autocommit connections with `prepare_threshold=0` (LangGraph's `from_conn_string` settings), `min_size=1`, opened and waited for. Reason: the stores and LangGraph's saver both assume autocommit, and a bad URL should fail at startup, as a store opened from a URL does.
- Each connection is checked as it is taken (`ConnectionPool.check_connection`). Reason: a long-lived server must survive a Postgres restart; the check is one round trip, still far cheaper than the connect and authentication it replaces.
- A store given a pool refuses a connection that isn't autocommit with tuple rows. Reason: a pool made per LangGraph's docs (`row_factory=dict_row`) would otherwise break every store's reads silently.
- A `PostgresThreadLock` fence holds one pool connection (`getconn`) for its execution and hands it back at `release`, unlocked; one whose unlock fails is closed first, and the pool replaces it. Reason: the test forbids every other way to connect, and a closed connection is the only one certain not to carry the session lock back.
- So `max_size` bounds the executions one process runs at once (each holds one connection, plus short ones for its stores and saver). Reason: a dedicated connection per fence outside the pool would be a second connection path to configure and close.
- The LangGraph host gives `PostgresSaver` the pool itself, one saver per execution, as LangGraph supports. Reason: borrowed, not rebuilt; each call takes and returns a pooled connection.
- `Harness(database=<url>)` opens the pool, exposes it as `Harness.pool`, and closes it at `Harness.close()` or when the harness is collected (`weakref.finalize`); only the LangGraph host takes it (PlainHost saves nothing). Reason: prd section 7 says Harness opens and closes one pool, and a harness that is never closed, or fails while building, leaks no connections.

Open edges: the server's shutdown should call `harness.close()` (#197; #175 owns `server/app.py`'s lifespan).
