"""MF1 (M3, #221): the MetricFlow format (A4, ADR 0114).

`tests/contract/data/metricflow/orders.yml` is adapted from the dbt Semantic
Layer docs' example (Apache-2.0, attributed in the file): it loads into
`MetricDefinition`s. Each of the data agent's metric files
(`examples/data_agent/metrics/`, which #221 writes for the news site) validates
against `dbt-semantic-interfaces`' JSON schemas, a test-only dependency.
"""

from pathlib import Path

from features.data import load_metrics
from tests.m3 import ROOT
from tests.support import stub_xfail

pytestmark = stub_xfail("#221")

DOCS_EXAMPLE = Path(__file__).parent / "data" / "metricflow"
AGENT_METRICS = ROOT / "examples" / "data_agent" / "metrics"
KINDS = {
    "order_total": "simple",
    "order_count": "simple",
    "food_orders": "simple",
    "food_order_pct": "ratio",
    "order_value_per_customer": "derived",
    "cumulative_order_total": "cumulative",
    "customers_with_orders": "simple",
}


def test_MF1_the_dbt_docs_example_loads():
    metrics = {m.name: m for m in load_metrics(DOCS_EXAMPLE)}
    assert {name: m.type for name, m in metrics.items()} == KINDS
    assert all(m.table == "orders" for m in metrics.values())
    assert all(m.source.endswith("orders.yml") for m in metrics.values())
    assert metrics["order_total"].measures == ["order_total"]
    assert "order_total" in metrics["order_total"].expression
    assert set(metrics["order_value_per_customer"].measures) == {
        "order_total",
        "customers_with_orders",
    }


def test_MF1_the_data_agents_metric_files_validate_against_the_schema():
    load_metrics(DOCS_EXAMPLE)  # the loader exists before the files are checked
    files = sorted(AGENT_METRICS.glob("*.yml")) + sorted(AGENT_METRICS.glob("*.yaml"))
    assert files, "examples/data_agent/metrics/ holds the news site's metric files"
    import importlib

    import yaml

    # A test-only dependency (#221), so imported only once the files exist.
    schemas = importlib.import_module("dbt_semantic_interfaces.parsing.schemas")
    metric_validator = schemas.metric_validator
    semantic_model_validator = schemas.semantic_model_validator

    seen = set()
    for path in files:
        document = yaml.safe_load(path.read_text())
        for model in document.get("semantic_models", []):
            semantic_model_validator.validate(model)
        for metric in document.get("metrics", []):
            metric_validator.validate(metric)
            seen.add(metric["name"])
    assert len(load_metrics(AGENT_METRICS)) == len(seen)
    named = " ".join(sorted(seen))
    for word in ("session", "page_view", "user", "click"):
        assert word in named, word
