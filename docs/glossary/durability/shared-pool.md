**Shared pool**:
The one `psycopg_pool` connection pool a server or a Postgres `Harness` opens at startup and closes at shutdown (ADR 0085). Every Postgres store, the thread lock and LangGraph's saver take their connections from it; a store given only a URL connects per operation instead.
_Avoid_: connection cache
