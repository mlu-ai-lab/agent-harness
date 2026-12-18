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

import asyncio
import math
import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from pydantic import JsonValue, ValidationError

from contract.data import (
    Aggregation,
    MetricDefinition,
    MetricFlowDocument,
    MetricFlowMetric,
    MetricFlowModel,
    MetricFlowReference,
    QueryEngine,
)
from contract.embeddings import Embedder
from features.skills import yaml_mapping
from kernel.effects import ToolCall, ToolFailure, ToolSpec
from kernel.pipeline import Stage
from kernel.ports import ToolContext, ToolPort

SQL = ToolSpec(
    name="sql",
    description="Run one read-only SELECT over the configured data views and return citable rows.",
    input_schema={
        "type": "object",
        "properties": {"query": {"type": "string", "minLength": 1}},
        "required": ["query"],
        "additionalProperties": False,
    },
)

SEARCH_METRICS = ToolSpec(
    name="search_metrics",
    description="Find citable metric definitions, including the source view and SQL measures.",
    input_schema={
        "type": "object",
        "properties": {
            "text": {"type": "string", "minLength": 1},
            "limit": {"type": "integer", "minimum": 1, "default": 5},
        },
        "required": ["text"],
        "additionalProperties": False,
    },
)


class DataExtension:
    stage = Stage.TOOL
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
        self.engine = engine
        self.max_rows = max_rows
        self.timeout_s = timeout_s
        self._metrics = tuple(metrics)
        self._metric_text = tuple(
            f"{metric.label}. {metric.description} ({metric.name.replace('_', ' ')})"
            for metric in self._metrics
        )
        self._embedder = embedder
        self._index: list[list[float]] | None = None
        self._index_lock = asyncio.Lock()

    async def _search(self, text: str, limit: int) -> list[MetricDefinition]:
        if not self._metrics:
            return []
        if self._embedder is None:
            query = _keywords(text)
            scores = [
                len(query & _keywords(definition)) for definition in self._metric_text
            ]
            ranked = (i for i in range(len(scores)) if scores[i])
        else:
            async with self._index_lock:
                if self._index is None:
                    vectors = await self._embedder.embed(self._metric_text)
                    if len(vectors) != len(self._metrics):
                        raise ValueError(
                            "Embedder returned the wrong number of metric vectors"
                        )
                    self._index = [_unit(vector) for vector in vectors]
            [query_vector] = await self._embedder.embed([text])
            query_unit = _unit(query_vector)
            scores = [math.sumprod(query_unit, row) for row in self._index]
            ranked = iter(range(len(scores)))
        order = sorted(ranked, key=lambda i: (-scores[i], self._metrics[i].name))
        return [self._metrics[i] for i in order[:limit]]

    def wrap_tools(self, tools: ToolPort) -> ToolPort:
        return _DataTools(tools, self)


class _DataTools(ToolPort):
    def __init__(self, inner: ToolPort, extension: DataExtension):
        self.inner = inner
        self.extension = extension

    async def run(self, call: ToolCall, ctx: ToolContext) -> JsonValue:
        if call.name == SEARCH_METRICS.name:
            text, limit = call.args.get("text"), call.args.get("limit", 5)
            if (
                call.args.keys() - {"text", "limit"}
                or not isinstance(text, str)
                or not text.strip()
                or type(limit) is not int
                or limit < 1
            ):
                raise ToolFailure(
                    "invalid_args", "search_metrics requires text and a positive limit"
                )
            try:
                hits = await self.extension._search(text, limit)
            except Exception as exc:
                raise ToolFailure("permanent", f"Metric search failed: {exc}") from exc
            return [hit.model_dump(mode="json") for hit in hits]
        if call.name != SQL.name:
            return await self.inner.run(call, ctx)
        query = call.args.get("query")
        if (
            set(call.args) != {"query"}
            or not isinstance(query, str)
            or not query.strip()
        ):
            raise ToolFailure("invalid_args", "sql requires a query string")
        try:
            result = await asyncio.to_thread(
                self.extension.engine.query,
                query,
                max_rows=self.extension.max_rows,
                timeout_s=self.extension.timeout_s,
            )
            return result.model_dump(mode="json")
        except ValueError as exc:
            raise ToolFailure("invalid_args", str(exc)) from exc
        except TimeoutError as exc:
            raise ToolFailure("permanent", "SQL query timed out") from exc
        except Exception as exc:
            raise ToolFailure("permanent", f"SQL query failed: {exc}") from exc


def _keywords(text: str) -> set[str]:
    return set(re.findall(r"[^\W_]+", text.casefold()))


def _unit(vector: list[float]) -> list[float]:
    norm = math.hypot(*vector)
    if not math.isfinite(norm) or not vector:
        raise ValueError("Embedder returned an invalid vector")
    return [value / norm for value in vector] if norm else vector


@dataclass(frozen=True)
class _MeasureSql:
    measures: tuple[str, ...]
    expression: str
    table: str


def _aggregate(agg: Aggregation, expr: str | int | bool) -> str:
    match agg:
        case "average":
            return f"AVG({expr})"
        case "count_distinct":
            return f"COUNT(DISTINCT {expr})"
        case "sum_boolean":
            return f"SUM(CAST({expr} AS INTEGER))"
        case _:
            return f"{agg.upper()}({expr})"


_METRIC_FIELDS = {
    "simple": {"measure", "expr", "metric_aggregation_params"},
    "cumulative": {"measure", "window", "grain_to_date"},
    "ratio": {"numerator", "denominator"},
    "derived": {"expr", "metrics"},
}

# Preserve SQL string literals and replace whole identifiers, including quoted names.
_SQL_TOKEN = re.compile(r"""'(?:''|[^'])*'|"(?:""|[^"])*"|[a-zA-Z_][a-zA-Z0-9_]*""")


def load_metrics(folder: Path) -> list[MetricDefinition]:
    """Read the authored catalogue and resolve metric dependencies at build time."""
    if not folder.is_dir():
        raise ValueError(f"{folder}: metrics must be a folder")
    models: dict[str, MetricFlowModel] = {}
    measures: dict[str, _MeasureSql] = {}
    metrics: dict[str, tuple[MetricFlowMetric, Path]] = {}
    for path in sorted(folder.iterdir()):
        if path.suffix not in {".yaml", ".yml"}:
            continue
        try:
            document = MetricFlowDocument.model_validate(
                yaml_mapping(path.read_text(encoding="utf-8"), document=str(path))
            )
        except (OSError, UnicodeError, ValidationError) as exc:
            raise ValueError(f"{path}: {exc}") from exc
        for model in document.semantic_models:
            if model.name in models:
                raise ValueError(
                    f"{path}: duplicate semantic_models.name {model.name!r}"
                )
            models[model.name] = model
            dates = {
                dimension.name
                for dimension in model.dimensions
                if dimension.type == "time"
            }
            if (
                date := model.defaults.agg_time_dimension
            ) is not None and date not in dates:
                raise ValueError(
                    f"{path}: {model.name}.defaults.agg_time_dimension: unknown time dimension {date!r}"
                )
            for measure in model.measures:
                if measure.name in measures:
                    raise ValueError(
                        f"{path}: duplicate measures.name {measure.name!r}"
                    )
                expr = measure.expr if measure.expr is not None else measure.name
                measures[measure.name] = _MeasureSql(
                    (measure.name,),
                    _aggregate(measure.agg, expr),
                    model.node_relation.alias,
                )
        for metric in document.metrics:
            if metric.name in metrics:
                raise ValueError(f"{path}: duplicate metrics.name {metric.name!r}")
            metrics[metric.name] = metric, path

    resolved: dict[str, _MeasureSql] = {}
    resolving: set[str] = set()

    def resolve(name: str) -> _MeasureSql:
        if name not in resolved:
            metric, path = metrics[name]
            resolving.add(name)
            try:
                resolved[name] = resolve_metric(metric, path)
            finally:
                resolving.remove(name)
        return resolved[name]

    def resolve_metric(metric: MetricFlowMetric, path: Path) -> _MeasureSql:
        params = metric.type_params

        def fail(field: str, reason: str) -> ValueError:
            return ValueError(f"{path}: {metric.name}.type_params.{field}: {reason}")

        if unexpected := params.model_fields_set - _METRIC_FIELDS[metric.type]:
            raise fail(min(unexpected), f"unsupported field for a {metric.type} metric")

        def reference(
            ref: str | MetricFlowReference | None, field: str, *, measure: bool = False
        ) -> _MeasureSql:
            if ref is None:
                raise fail(field, "missing reference")
            name = ref.name if isinstance(ref, MetricFlowReference) else ref
            if not measure and name in metrics:
                if name in resolving:
                    raise fail(field, f"cyclic metric reference to {name!r}")
                return resolve(name)
            if measure and name in measures:
                return measures[name]
            kind = "measure" if measure else "metric"
            raise fail(field, f"unknown {kind} {name!r}")

        match metric.type:
            case "simple" | "cumulative":
                if params.window is not None and params.grain_to_date is not None:
                    raise fail("window", "cannot combine with grain_to_date")
                if (aggregation := params.metric_aggregation_params) is not None:
                    model = models.get(aggregation.semantic_model)
                    if model is None:
                        raise fail(
                            "metric_aggregation_params.semantic_model",
                            f"unknown semantic model {aggregation.semantic_model!r}",
                        )
                    if params.measure is not None:
                        raise fail(
                            "measure", "cannot combine with metric_aggregation_params"
                        )
                    expr = params.expr or metric.name
                    return _MeasureSql(
                        (metric.name,),
                        _aggregate(aggregation.agg, expr),
                        model.node_relation.alias,
                    )
                if params.expr is not None:
                    raise fail("expr", "requires metric_aggregation_params")
                return reference(params.measure, "measure", measure=True)
            case "ratio":
                numerator = reference(params.numerator, "numerator")
                denominator = reference(params.denominator, "denominator")
                inputs = [numerator, denominator]
                expression = (
                    f"({numerator.expression}) / NULLIF(({denominator.expression}), 0)"
                )
            case "derived":
                if not params.expr or not params.metrics:
                    raise fail(
                        "expr" if not params.expr else "metrics",
                        "missing derived input",
                    )
                aliases: dict[str, _MeasureSql] = {}
                for ref in params.metrics:
                    alias = ref.alias or ref.name
                    if alias in aliases:
                        raise fail("metrics", f"duplicate input name {alias!r}")
                    aliases[alias] = reference(ref, "metrics")
                inputs = list(aliases.values())

                def substitute(token: re.Match[str]) -> str:
                    key = token[0].strip('"')
                    return (
                        f"({aliases[key].expression})" if key in aliases else token[0]
                    )

                expression = _SQL_TOKEN.sub(substitute, params.expr)
        table = inputs[0].table
        if any(item.table != table for item in inputs):
            raise fail(
                "metrics" if metric.type == "derived" else "denominator",
                "inputs must resolve to the same table",
            )
        names = tuple(dict.fromkeys(name for item in inputs for name in item.measures))
        return _MeasureSql(names, expression, table)

    catalogue = []
    for name, (metric, path) in metrics.items():
        sql = resolve(name)
        catalogue.append(
            MetricDefinition(
                metric_id=f"metric:{name}",
                name=name,
                label=metric.label or name.replace("_", " ").capitalize(),
                description=metric.description,
                type=metric.type,
                measures=list(sql.measures),
                expression=sql.expression,
                table=sql.table,
                source=path.name,
            )
        )
    return catalogue
