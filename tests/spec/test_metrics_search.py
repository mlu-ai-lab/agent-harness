"""U75 (M3, #221): metric definitions in MetricFlow YAML and `search_metrics` (A4).

The catalogue is `tests/spec/data/metrics/news.yml`: one semantic model over the
`traffic` table and seven metrics (simple, ratio, derived, cumulative). Ranking
is pinned by each fixed query's best hit, so the order holds whatever text of a
definition is embedded (ADR 0117).
"""

import shutil

import pytest

from features.data import DataExtension, load_metrics
from kernel.ports import Finished
from tests.blocks import blocks_harness, requests_at
from tests.data_agent import (
    METRICS,
    analyst_file,
    search,
    tiny_news,
    tool_names,
    tool_results,
)
from tests.m3 import CountingEmbedder
from tests.support import ScriptedModel, final, response, stub_xfail

pytestmark = stub_xfail("#221")

NAMES = {
    "sessions": "simple",
    "page_views": "simple",
    "impressions": "simple",
    "clicks": "simple",
    "click_through_rate": "ratio",
    "pages_per_session": "derived",
    "sessions_7d": "cumulative",
}
HIT = {
    "metric_id",
    "name",
    "label",
    "description",
    "type",
    "measures",
    "expression",
    "table",
    "source",
}
# A fixed query and the metric it must rank first, with the local model.
BEST = {
    "the share of article links shown that readers clicked": "click_through_rate",
    "how many pages a visit views on average": "pages_per_session",
    "visits summed over the last seven days": "sessions_7d",
}


def engine(folder):
    from ports.duckdb import DuckDBEngine

    return DuckDBEngine(folder)


def test_U75_metricflow_yaml_loads_every_metric_kind():
    metrics = {m.name: m for m in load_metrics(METRICS)}
    assert {name: m.type for name, m in metrics.items()} == NAMES
    for name, metric in metrics.items():
        assert metric.metric_id == f"metric:{name}"
        assert metric.table == "traffic"
        assert metric.source.endswith("news.yml")
        assert metric.label and metric.description
    ctr = metrics["click_through_rate"]
    assert set(ctr.measures) == {"clicks", "impressions"}
    assert "clicks" in ctr.expression and "impressions" in ctr.expression
    assert "/" in ctr.expression
    assert metrics["sessions"].measures == ["sessions"]
    assert "sessions" in metrics["sessions"].expression
    assert set(metrics["pages_per_session"].measures) == {"page_views", "sessions"}


def test_U75_a_malformed_file_fails_naming_file_and_field(tmp_path):
    folder = tmp_path / "metrics"
    shutil.copytree(METRICS, folder)
    (folder / "broken.yml").write_text("metrics:\n  - name: [unclosed\n")
    with pytest.raises(ValueError, match=r"broken\.yml"):
        load_metrics(folder)
    (folder / "broken.yml").write_text(
        "metrics:\n  - name: lost\n    label: Lost\n    description: x\n"
        "    type: simple\n    type_params:\n      measure: bogus_measure\n"
    )
    with pytest.raises(ValueError, match=r"broken\.yml") as raised:
        load_metrics(folder)
    assert "bogus_measure" in str(raised.value)
    (folder / "broken.yml").write_text(
        "metrics:\n  - name: odd\n    label: Odd\n    description: x\n"
        "    type: sideways\n    type_params:\n      measure: sessions\n"
    )
    with pytest.raises(ValueError, match=r"broken\.yml") as raised:
        load_metrics(folder)
    assert "type" in str(raised.value)


def test_U75_a_bad_metrics_folder_fails_the_build(tmp_path):
    folder = tmp_path / "metrics"
    shutil.copytree(METRICS, folder)
    (folder / "broken.yml").write_text(
        "metrics:\n  - name: lost\n    label: Lost\n    description: x\n"
        "    type: simple\n    type_params:\n      measure: bogus_measure\n"
    )
    data = tiny_news(tmp_path / "data")
    with pytest.raises(ValueError, match=r"broken\.yml"):
        blocks_harness(
            tmp_path,
            {"analyst": analyst_file(data, metrics=folder)},
            ScriptedModel({}),
            runtime="plain",
        )


async def test_U75_search_metrics_is_read_and_each_hit_is_citable(tmp_path):
    data = tiny_news(tmp_path / "data")
    harness = blocks_harness(
        tmp_path,
        {"analyst": analyst_file(data, metrics=METRICS)},
        ScriptedModel({}),
        runtime="plain",
    )
    risks = tool_names(harness, "analyst")
    assert risks["search_metrics"] == "read" and risks["sql"] == "read"
    extension = DataExtension(engine(data), load_metrics(METRICS))
    hits = await search(extension, "rate", limit=3)
    assert 1 <= len(hits) <= 3
    assert set(hits[0]) == HIT
    assert hits[0]["metric_id"] == "metric:click_through_rate"  # the only "rate"
    assert hits[0]["table"] == "traffic" and hits[0]["source"].endswith("news.yml")
    window = await search(extension, "seven-day window")
    assert window[0]["metric_id"] == "metric:sessions_7d"


async def test_U75_with_the_local_embedder_fixed_queries_rank_in_a_pinned_order(
    tmp_path, local_embedder
):
    data = tiny_news(tmp_path / "data")
    extension = DataExtension(
        engine(data), load_metrics(METRICS), embedder=local_embedder
    )
    for query, best in BEST.items():
        hits = await search(extension, query, limit=7)
        assert len(hits) == 7
        assert hits[0]["metric_id"] == f"metric:{best}", (query, hits[0])
    again = await search(extension, next(iter(BEST)), limit=7)
    first = await search(extension, next(iter(BEST)), limit=7)
    assert [h["metric_id"] for h in again] == [h["metric_id"] for h in first]


async def test_U75_a_replay_serves_the_hits_with_no_embedding_call(
    tmp_path, local_embedder
):
    data = tiny_news(tmp_path / "data")
    counting = CountingEmbedder(local_embedder)
    extension = DataExtension(engine(data), load_metrics(METRICS), embedder=counting)
    model = ScriptedModel(
        {
            ("llm:0",): response(
                calls=[("call_0", "search_metrics", {"text": "click-through rate"})]
            ),
            ("llm:1",): final("found"),
        }
    )
    harness = blocks_harness(
        tmp_path,
        {"analyst": analyst_file(data, metrics=METRICS)},
        model,
        runtime="plain",
        extensions={"analyst": [extension]},
    )
    done = await harness.run("analyst", "Which metric is CTR?", thread="t1")
    assert isinstance(done, Finished) and done.result.answer == "found"
    [hits] = tool_results(requests_at(model, ("llm:1",)), "search_metrics")
    assert hits[0]["metric_id"] == "metric:click_through_rate"
    calls = len(counting.calls)
    assert calls >= 1  # the index was built inside the tool's step
    report = await harness.replay(done.run_id)
    assert report.first_divergence is None and report.live_calls == 0
    assert len(counting.calls) == calls
