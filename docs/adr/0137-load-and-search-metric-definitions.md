# 0137 · Load and search MetricFlow definitions in the data block

Status: proposed in #221, 2026-12-18

- Load all YAML definitions before resolving references across files. Reject duplicate names, unresolved references, cycles and expressions that need more than one table. Reason: each search hit describes one citable metric over one view.
- Resolve each metric to a SQL expression for its measures. A cumulative hit supplies the base aggregate and relies on its definition to describe the window. Reason: the caller chooses the time grouping of its query.
- Expose `search_metrics` when the agent file configures `data.metrics`. Reason: an agent with a SQL-only data block has no catalogue to search.
- Cache the catalogue vectors in the extension on its first tool call. Sort by cosine similarity or keyword overlap with ties by metric name. Reason: searches reuse the index and recorded tool results reproduce the hit order on replay.
- Use `dbt-semantic-interfaces==0.9.0` in the development dependency group for MF1. Reason: its schema covers the authored files and the pin preserves the existing Click and embedding model dependencies.

Open edges: none.
