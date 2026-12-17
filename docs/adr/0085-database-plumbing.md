# 0085 · One shared Postgres pool per server; migrations as numbered SQL with a version table

Status: proposed for Mi's review in the M2 spec PR, 2026-12-17 (M2 grilling)

- One `psycopg-pool` pool per server serves every Postgres store, the thread lock and LangGraph's checkpointer; given only a URL, a store keeps its connection per operation (#110, bot-decided, 85%). Reason: a long-lived server shouldn't pay a connect and authentication round trip per operation, and scripts and tests keep working unchanged.
- Migrations copy LangGraph's checkpointer pattern: numbered plain-SQL changes plus a version table, applied at startup under the schema lock, tested on a fresh database and on the previous release's schema, on SQLite and Postgres (#92, bot-decided, 55%). The ticket first confirms the pattern in LangGraph's source. Reason: it needs no migration tool, and the checkpointer we already depend on has run it in production.
- Today's `CREATE TABLE IF NOT EXISTS` statements and ADR 0080's `ADD COLUMN` checks become the first numbered changes. Reason: every database made by an earlier commit migrates the same way.

Open edges: if LangGraph's pattern turns out not to be what the decision assumed, #92 records the difference and asks before diverging.
