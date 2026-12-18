"""The data block (A4, #219, #221, ADR 0114): two read tools whose results carry ids
the agent can cite (F10).

- `sql(query: str)`: one read-only SELECT through the `QueryEngine`; the result
  is a `QueryResult` as JSON. Anything but one SELECT is `invalid_args` and
  changes nothing; a query past `timeout_s` is `permanent`; more than `max_rows`
  rows come back cut, with the full `row_count`.
- `search_metrics(text: str, limit: int = 5)`: the metric definitions closest to
  `text`, by embedding similarity through the `Embedder` (P7), or by keyword
  match with no embedder. Each hit gives `metric:<name>`, label, description,
  type, measures, the SQL expression they resolve to, the table and the source
  file. The index is built inside the tool's durable step on first use.

The agent file turns it on with `data: {files: <folder>, metrics: <folder>,
max_rows: 200, timeout_s: 30}`; the Harness builds it over `DuckDBEngine(files)`
unless the agent's own extensions already provide "data". Metric definitions
are MetricFlow YAML (`load_metrics`), read through the one `yaml` module
(`features/skills.py`).
"""

from collections.abc import Sequence
from pathlib import Path

from contract.data import MetricDefinition, QueryEngine
from contract.embeddings import Embedder
from kernel.pipeline import Stage
from kernel.ports import ToolPort


class DataExtension:
    stage = Stage.REDACT
    provides = frozenset({"data"})

    def __init__(
        self,
        engine: QueryEngine,
        metrics: Sequence[MetricDefinition] = (),
        *,
        embedder: Embedder | None = None,
        max_rows: int = 200,
        timeout_s: float = 30,
    ):
        raise NotImplementedError("#219: DataExtension (A4)")

    def wrap_tools(self, tools: ToolPort) -> ToolPort:
        raise NotImplementedError("#219: DataExtension.wrap_tools (A4)")


def load_metrics(folder: Path) -> list[MetricDefinition]:
    """Every MetricFlow YAML file in `folder` (semantic models with entities,
    dimensions and measures; simple, ratio, derived and cumulative metrics), as
    `MetricDefinition`s. A malformed file, or a metric naming an unknown measure
    or semantic model, raises ValueError naming the file and the field."""
    raise NotImplementedError("#221: load_metrics (A4)")
