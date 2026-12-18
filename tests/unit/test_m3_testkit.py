"""The M3 kit works before the code it tests (#216): the fake Braintrust, the cited
answers, the run records, the small datasets and the helpers the M3 tests share."""

import asyncio
import csv
import gzip
import json
import urllib.error
import urllib.request
from decimal import Decimal

import pytest
import yaml

from contract.records import RunRecord
from tests.data_agent import METRICS, tiny_news
from tests.m3 import (
    GA4_FIELDS,
    Q_SOURCES,
    Q_TOTAL,
    ROOT,
    CitedAnswers,
    FakeBraintrust,
    KeywordEmbedder,
    change,
    daily_means,
    is_ga4_column,
    metric_value,
    read_csv,
    run_record,
    tiny_ga4,
)


def post(url, body, *, gz=False):
    data = json.dumps(body).encode()
    headers = {"Content-Type": "application/json"}
    if gz:
        data, headers["Content-Encoding"] = gzip.compress(data), "gzip"
    request = urllib.request.Request(url, data=data, headers=headers, method="POST")
    with urllib.request.urlopen(request, timeout=5) as response:
        return json.loads(response.read() or b"null")


def test_fake_braintrust_answers_the_sdk_and_merges_rows():
    fake = FakeBraintrust()
    try:
        login = post(fake.url + "/api/apikey/login", {})
        assert login["org_info"][0]["api_url"] == fake.url
        assert post(fake.url + "/v1/project", {"name": "p"})["id"]
        assert post(fake.url + "/v1/experiment", {"name": "e"})["id"]
        post(fake.url + "/logs3", {"rows": [{"id": "1", "input": "q"}]})
        post(fake.url + "/logs3", {"rows": [{"id": "1", "output": "a"}]}, gz=True)
        post(fake.url + "/logs3", {"rows": [{"id": "2", "input": "r"}]})
        rows = sorted(fake.wait_rows(2), key=lambda r: r["id"])
        assert rows == [
            {"id": "1", "input": "q", "output": "a"},
            {"id": "2", "input": "r"},
        ]
        fake.failing = True
        with pytest.raises(urllib.error.HTTPError):
            post(fake.url + "/logs3", {"rows": []})
    finally:
        fake.close()


def test_the_cited_answers_hold_the_numbers_they_claim():
    cited = CitedAnswers()
    assert set(cited.queries) == {Q_SOURCES, Q_TOTAL}
    sources = cited.queries[Q_SOURCES].rows
    assert sources[0][1:] == [12840, 3210, 0.7497]
    drop = float(str(sources[0][3]))
    assert round(drop * 100) == 75 and round(drop * 100, 1) == 75.0
    assert round(drop * 100, 1) != 74.9
    assert 3210 / 12840 == 0.25  # the arithmetic answer's number, which no row holds
    assert all(f"[q:{Q_SOURCES}]" in a for a in (cited.good, cited.miscopied))
    assert "40%" in cited.task and "6 sections" in cited.task
    assert json.loads(json.dumps(cited.sql_results()))[Q_TOTAL]["rows"] == [[1234567]]


def test_a_run_record_is_valid_and_changes_by_field():
    record = run_record()
    assert RunRecord.model_validate_json(record.model_dump_json()) == record
    assert [e.kind for e in record.effects] == [
        "llm",
        "tool:sql",
        "tool:publish",
        "llm",
    ]
    assert run_record(run_id="r-9").run_id == "r-9"


def test_the_record_schema_pin_is_the_section_7_shape():
    pinned = json.loads((ROOT / "contract" / "records.schema.json").read_text())
    assert pinned == RunRecord.model_json_schema()


def test_tiny_news_is_small_and_fixed(tmp_path):
    folder = tiny_news(tmp_path / "data")
    rows = read_csv(folder / "traffic.csv")
    assert len(rows) == 300
    assert sum(int(r["sessions"]) for r in rows) == sum(
        100 + 10 * s + 5 * d + n + day
        for day in range(1, 11)
        for s in range(3)
        for d in range(2)
        for n in range(5)
    )
    assert (
        tiny_news(tmp_path / "again").joinpath("traffic.csv").read_bytes()
        == (folder / "traffic.csv").read_bytes()
    )


def test_the_metric_helpers_compute_daily_means_and_ratios():
    rows = [
        {"date": "2026-11-01", "s": "10", "c": "1"},
        {"date": "2026-11-01", "s": "10", "c": "3"},
        {"date": "2026-11-02", "s": "5", "c": "1"},
    ]
    assert metric_value(rows, "s") == 25
    assert metric_value(rows, "c/s") == pytest.approx(5 / 25)
    assert daily_means(rows, "s", "2026-11-02") == (20, 5)
    assert change(rows, "s", "2026-11-02") == pytest.approx(-0.75)


def test_tiny_ga4_has_only_public_sample_columns(tmp_path):
    path = tiny_ga4(tmp_path / "ga4")
    with path.open(newline="") as stream:
        header = next(csv.reader(stream))
    assert all(is_ga4_column(c) for c in header)
    assert not is_ga4_column("customer_email")
    assert "event_name" in GA4_FIELDS


def test_the_metric_fixture_is_metricflow_shaped():
    document = yaml.safe_load((METRICS / "news.yml").read_text())
    measures = {m["name"] for m in document["semantic_models"][0]["measures"]}
    metrics = {m["name"]: m["type"] for m in document["metrics"]}
    assert {"simple", "ratio", "derived", "cumulative"} == set(metrics.values())
    simple = {
        m["type_params"]["measure"]
        for m in document["metrics"]
        if m["type"] == "simple"
    }
    assert simple <= measures


def test_the_keyword_embedder_is_deterministic():
    embedder = KeywordEmbedder(["click", "rain"])
    vectors = asyncio.run(embedder.embed(["Click click", "rain"]))
    assert vectors == [[2.0, 0.0], [0.0, 1.0]]
    assert embedder.calls == [["Click click", "rain"]]


def test_the_spend_scenario_reports_the_spend_pause(tmp_path):
    from tests.support import run_module

    result = run_module("tests.spend_limits_scenario", tmp_path / "x", "start")
    assert result["questions"] == ["llm:3/spend:1"]
    assert Decimal(result["spent"]) == Decimal("0.03")
