"""The data block's protocols and shapes (A4, #219, #221; F10, #224; ADR 0114).

In `contract/` so `features/data.py` (the `sql` and `search_metrics` tools) and
`ports/duckdb.py` (the engine) can both import them (the layer rule).

A `QueryResult` is what F10 cites: `query_id` is a short sha256 of the
normalised SQL and the data files' content hash, so the same query on the same
files has the same id, and a replay cites the same thing. `tables` are the views
the query read; `at` is when it ran (ISO 8601, UTC).
"""

from typing import Annotated, Literal, Protocol

from pydantic import BaseModel, ConfigDict, JsonValue, StringConstraints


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


# The authoring subset of MetricFlow that resolves to a single data view.
# The published dbt-semantic-interfaces schema is exercised separately in MF1.
Name = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]*$")]
SqlExpression = str | int | bool
Aggregation = Literal[
    "sum", "min", "max", "average", "count", "count_distinct", "sum_boolean", "median"
]


class MetricFlowMeasure(BaseModel):
    name: Name
    agg: Aggregation
    expr: SqlExpression | None = None
    non_additive_dimension: None = None
    agg_params: None = None


class _Entity(BaseModel):
    name: Name
    type: Literal["primary", "unique", "foreign", "natural"]
    expr: SqlExpression | None = None


class _TimeDimensionParams(BaseModel):
    time_granularity: Literal[
        "nanosecond",
        "microsecond",
        "millisecond",
        "second",
        "minute",
        "hour",
        "day",
        "week",
        "month",
        "quarter",
        "year",
    ]


class _TimeDimension(BaseModel):
    name: Name
    type: Literal["time"]
    type_params: _TimeDimensionParams
    expr: SqlExpression | None = None


class _CategoricalDimension(BaseModel):
    name: Name
    type: Literal["categorical"]
    expr: SqlExpression | None = None


class _Relation(BaseModel):
    alias: str
    schema_name: str


class _Defaults(BaseModel):
    agg_time_dimension: Name | None = None


class MetricFlowModel(BaseModel):
    name: Name
    node_relation: _Relation
    defaults: _Defaults = _Defaults()
    entities: list[_Entity] = []
    dimensions: list[_TimeDimension | _CategoricalDimension] = []
    measures: list[MetricFlowMeasure] = []


class MetricFlowReference(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: Name
    alias: Name | None = None


class _MetricAggregation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    semantic_model: Name
    agg: Aggregation


class _MetricParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    measure: Name | MetricFlowReference | None = None
    numerator: Name | MetricFlowReference | None = None
    denominator: Name | MetricFlowReference | None = None
    expr: str | None = None
    metrics: list[MetricFlowReference] = []
    window: str | None = None
    grain_to_date: str | None = None
    metric_aggregation_params: _MetricAggregation | None = None


class MetricFlowMetric(BaseModel):
    name: Name
    type: Literal["simple", "ratio", "derived", "cumulative"]
    label: str = ""
    description: str = ""
    type_params: _MetricParams
    filter: None = None  # A filter may require MetricFlow's dimension joins.


class MetricFlowDocument(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: int | None = None
    semantic_models: list[MetricFlowModel] = []
    metrics: list[MetricFlowMetric] = []
