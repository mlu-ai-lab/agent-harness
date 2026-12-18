"""Regression checks for the MetricFlow subset and its lazy search index."""

import asyncio

import pytest

from features.data import DataExtension, load_metrics
from tests.data_agent import METRICS, search


def test_metrics_resolve_across_files_and_expand_derived_aliases(tmp_path):
    (tmp_path / "model.yml").write_text("""
semantic_models:
  - name: purchases
    node_relation: {schema_name: main, alias: orders}
    measures:
      - {name: revenue, agg: sum, expr: amount}
      - {name: people, agg: count_distinct, expr: customer_id}
""")
    (tmp_path / "metrics.yaml").write_text("""
metrics:
  - name: revenue_per_person
    type: derived
    type_params:
      expr: sales / customers
      metrics:
        - {name: total_revenue, alias: sales}
        - {name: audience, alias: customers}
  - name: audience
    type: simple
    type_params: {measure: {name: people}}
  - name: total_revenue
    type: simple
    type_params: {measure: revenue}
""")
    results = {metric.name: metric for metric in load_metrics(tmp_path)}
    metric = results["revenue_per_person"]
    assert metric.measures == ["revenue", "people"]
    assert metric.table == "orders"
    assert metric.expression == "(SUM(amount)) / (COUNT(DISTINCT customer_id))"
    assert metric.source.endswith("metrics.yaml")


def test_cycle_names_the_file_and_reference(tmp_path):
    (tmp_path / "cycle.yaml").write_text("""
metrics:
  - name: cyclic
    type: ratio
    type_params: {numerator: cyclic, denominator: cyclic}
""")
    with pytest.raises(ValueError, match=r"cycle\.yaml.*numerator.*cyclic"):
        load_metrics(tmp_path)


def test_unknown_semantic_model_names_the_file_and_field(tmp_path):
    (tmp_path / "unknown.yml").write_text("""
metrics:
  - name: missing
    type: simple
    type_params:
      expr: count
      metric_aggregation_params: {semantic_model: unknown, agg: sum}
""")
    with pytest.raises(ValueError, match=r"unknown\.yml.*semantic_model.*unknown"):
        load_metrics(tmp_path)


async def test_concurrent_searches_build_the_index_once():
    class Embedder:
        model = "fake"

        def __init__(self):
            self.batches = []

        async def embed(self, texts):
            self.batches.append(len(texts))
            await asyncio.sleep(0)
            return [[1.0, 0.0] for _ in texts]

    metrics = load_metrics(METRICS)
    embedder = Embedder()
    extension = DataExtension(None, metrics, embedder=embedder)
    assert embedder.batches == []
    first, second = await asyncio.gather(
        search(extension, "visits", limit=1),
        search(extension, "visits", limit=2),
    )
    assert first == second[:1]
    assert embedder.batches == [len(metrics), 1, 1]
