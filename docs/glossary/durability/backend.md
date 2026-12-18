**Backend**:
The database every store and the checkpointer of one harness use: SQLite (a file, for unit tests and local runs) or Postgres (a `postgresql://` URL). One harness never mixes them.
_Avoid_: driver, engine (that is the runtime)
