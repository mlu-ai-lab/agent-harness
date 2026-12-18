# 0129 · Load DuckDB data before locking external access

Status: proposed in #219, 2026-12-18

- Import the configured folder's regular CSV and Parquet files into a lazy in-memory snapshot. Reason: locking all DuckDB file access before model SQL runs protects the source files even if a check above the engine is bypassed, including against copying over a permitted input path.
- Keep a view per file over the private snapshot tables. Reason: DuckDB 1.5.6 can protect the in-memory catalog with a read-only transaction even though it cannot open the database itself in read-only mode. Each query starts a fresh transaction so an interrupt cannot leave later queries in an aborted transaction.
- Use DuckDB's parsed statement for the query id and its unoptimized logical plan for table provenance. Reason: the parser distinguishes comments from literal whitespace, and the plan resolves aliases, joins and CTEs against the catalog before any source scans can be optimized away.
- Open the snapshot on first use. Reason: a Harness replay can rebuild its tool schemas and serve recorded results without opening DuckDB or its files.

Open edges: none.
