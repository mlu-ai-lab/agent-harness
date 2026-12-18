# 0129 · Load DuckDB data before locking external access

Status: proposed in #219, 2026-12-18

- Import the configured folder's regular CSV and Parquet files into a lazy in-memory snapshot. Reason: locking all DuckDB file access before model SQL runs protects the source files even if a check above the engine is bypassed, including against copying over a permitted input path.
- Keep a view per file over the private snapshot tables. Reason: DuckDB 1.5.6 cannot open an in-memory catalog in read-only mode, so the statement check protects the transient catalog while the locked engine settings protect the filesystem and network.
- Use DuckDB's parsed statement for the query id and its unoptimized logical plan for table provenance. Reason: the parser distinguishes comments from literal whitespace, and the plan resolves aliases, joins and CTEs against the catalog before any source scans can be optimized away.
- Open the snapshot on first use. Reason: a Harness replay can rebuild its tool schemas and serve recorded results without opening DuckDB or its files.

Open edges: none.
