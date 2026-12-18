"""The data block's protocols and shapes (A4, #219, #221; F10, #224; ADR 0114).

In `contract/` so `features/data.py` (the `sql` and `search_metrics` tools) and
`ports/duckdb.py` (the engine) can both import them (the layer rule).

A `QueryResult` is what F10 cites: `query_id` is a short sha256 of the
normalised SQL and the data files' content hash, so the same query on the same
files has the same id, and a replay cites the same thing. `tables` are the views
the query read; `at` is when it ran (ISO 8601, UTC).
"""

from typing import Literal, Protocol

from pydantic import BaseModel, JsonValue


class QueryResult(BaseModel):
    query_id: str
    tables: list[str]
    at: str  # ISO 8601, UTC
    columns: list[str]
    rows: list[list[JsonValue]]
    row_count: int  # every row the query gave, also when `rows` is cut
    truncated: bool


class QueryEngine(Protocol):
    def query(self, sql: str, *, max_rows: int, timeout_s: float) -> QueryResult:
        """Run one read-only SELECT. Raises ValueError for anything else (a write,
        two statements, a file or URL reader) and TimeoutError past `timeout_s`."""
        raise NotImplementedError

    def tables(self) -> list[str]:
        """The views the engine serves, one per data file."""
        raise NotImplementedError


class MetricDefinition(BaseModel):
    """One MetricFlow metric, resolved to what the agent needs to query and cite it."""

    metric_id: str  # "metric:<name>", the id the agent cites
    name: str
    label: str
    description: str
    type: Literal["simple", "ratio", "derived", "cumulative"]
    measures: list[str]
    expression: str  # the SQL its measures resolve to
    table: str
    source: str  # the YAML file it came from


class Citation(BaseModel):
    ref: str  # "q:<query_id>" or "metric:<name>"
    tables: list[str] = []
    at: str | None = None
