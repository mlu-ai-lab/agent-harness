# 0114 · Data tools: DuckDB behind one read-only `sql` tool, metric definitions in MetricFlow YAML behind `search_metrics`

Status: proposed for Mi's review in the M3 spec PR, 2026-12-17 (M3 grilling, decisions Q4a and Q5)

- The query engine is DuckDB, through one read-only `sql` tool over the synthetic files and the GA4 slice (A4, #219). `duckdb` is imported only in `ports/duckdb.py`; the tool comes from the data block (`features/data.py`, agent-file key `data:`), so any agent can turn it on. Reason: an embedded engine needs no server in CI, reads Parquet and CSV directly, and one tool is one thing to make read-only.
- Read-only twice: the tool accepts a single `SELECT` and refuses anything else as `invalid_args`, and DuckDB's own settings (no external access, no extension installs, locked configuration, read-only views) refuse the same. Reason: a parser gap alone must not be able to write or reach out.
- Each result carries a `query_id` (a short sha256 of the normalised SQL and the data files' content hash), the tables it read and when it ran. Reason: that is what F10 cites (ADR 0115), and a stable id means a replay cites the same query.
- Metric definitions use the dbt Semantic Layer (MetricFlow) YAML format: semantic models (entities, dimensions, measures) and metrics (simple, ratio, derived, cumulative) (#221). We load the subset we use into our own pydantic models, through the one `yaml` module; `dbt-semantic-interfaces` validates our files in a contract test only. Reason: a published format people already write, without a dbt runtime in production.
- `search_metrics` is a read tool that returns metric ids (`metric:<name>`) the agent can cite, with each metric's definition and the SQL its measures resolve to. It ranks by embedding similarity through P7 (ADR 0116), with a keyword match when no embedder is set. Reason: the agent should use the agreed definition of a metric, and say which one it used.

Open edges: none.
