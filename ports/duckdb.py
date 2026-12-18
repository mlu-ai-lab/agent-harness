"""The query engine (A4, #219, ADR 0114): DuckDB, the one module that imports duckdb.

`DuckDBEngine(folder)` serves one read-only view per Parquet or CSV file in
`folder`, named after the file's stem, from an in-memory database. Read-only
twice: `query` accepts a single SELECT (or WITH ... SELECT) and raises
ValueError for anything else, and DuckDB's own settings refuse the same (no
external access, no extension installs or loads, locked configuration, no file
reads outside `folder`), so a parser gap can't write or reach out.
"""

from pathlib import Path
from typing import Any

from contract.data import QueryEngine, QueryResult


class DuckDBEngine(QueryEngine):
    # The engine's configured DuckDB connection, read-only with external access
    # off; DQ1 runs refused statements on it past the parser check (ADR 0117).
    connection: Any

    def __init__(self, folder: Path):
        raise NotImplementedError("#219: DuckDBEngine (A4)")

    def query(self, sql: str, *, max_rows: int, timeout_s: float) -> QueryResult:
        raise NotImplementedError("#219: DuckDBEngine.query (A4)")

    def tables(self) -> list[str]:
        raise NotImplementedError("#219: DuckDBEngine.tables (A4)")
