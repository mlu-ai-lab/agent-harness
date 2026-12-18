"""Nightly fetch and manifest behavior without a Google account."""

import json

import pytest

from scripts import ga4_slice
from tests.m3 import ROOT

MANIFEST = ROOT / "examples/data_agent/ga4/manifest.json"
ROWS = [
    ("20210101", "page_view", "mobile"),
    ("20210102", "page_view", "desktop"),
]


@pytest.fixture
def folder(tmp_path):
    manifest = json.loads(MANIFEST.read_text())
    manifest.update(row_count=len(ROWS), sha256=None)
    (tmp_path / "manifest.json").write_text(json.dumps(manifest))
    return tmp_path


def test_unpinned_fetch_reports_observation_without_publishing(folder):
    observed = ga4_slice.fetch(folder, lambda *args: ROWS)
    assert observed["row_count"] == len(ROWS)
    assert len(observed["sha256"]) == 64
    assert not (folder / "events.csv").exists()
    assert json.loads((folder / "manifest.json").read_text())["sha256"] is None


def test_pinned_fetch_checks_before_replacing_the_slice(folder):
    manifest_path = folder / "manifest.json"
    observed = ga4_slice.fetch(folder, lambda *args: ROWS)
    manifest_path.write_text(json.dumps(observed))
    ga4_slice.fetch(folder, lambda *args: ROWS)
    committed = (folder / "events.csv").read_bytes()
    assert ga4_slice.check(folder) == observed

    changed = [("20210101", "page_view", "tablet"), ROWS[1]]
    with pytest.raises(ValueError, match="sha256"):
        ga4_slice.fetch(folder, lambda *args: changed)
    assert (folder / "events.csv").read_bytes() == committed


def test_bootstrap_requires_the_configured_number_of_rows(folder):
    with pytest.raises(ValueError, match="row_count"):
        ga4_slice.fetch(folder, lambda *args: ROWS[:1])
    assert not (folder / "events.csv").exists()


def test_manifest_checks_that_event_dates_are_inside_the_slice(folder):
    path = folder / "events.csv"
    path.write_text(
        "event_date,event_name,device_category\n20210201,page_view,mobile\n"
    )
    ga4_slice.write_manifest(
        folder, dataset=ga4_slice.DATASET, start="2021-01-01", end="2021-01-21"
    )
    with pytest.raises(ValueError, match="event_date"):
        ga4_slice.check(folder)


def test_bigquery_adapter_binds_fixed_public_source_and_limits(monkeypatch):
    from types import SimpleNamespace

    from ports import bigquery

    captured = {}

    class Client:
        @staticmethod
        def from_service_account_info(info, *, project, location):
            assert info == {"project_id": "personal-test"}
            assert project == "personal-test"
            assert location == "US"
            return Client()

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            pass

        def query(self, sql, *, job_config, timeout):
            captured.update(sql=sql, config=job_config)
            return SimpleNamespace(
                result=lambda *, timeout: [
                    {
                        "event_date": "20210101",
                        "event_name": "page_view",
                        "device_category": "mobile",
                    }
                ]
            )

    sdk = SimpleNamespace(
        Client=Client,
        QueryJobConfig=lambda **options: options,
        ScalarQueryParameter=lambda *args: args,
    )
    monkeypatch.setattr(bigquery, "import_module", lambda name: sdk)
    assert (
        list(
            bigquery.ga4_rows(
                '{"project_id":"personal-test"}', "20210101", "20210121", 1000
            )
        )
        == ROWS[:1]
    )
    assert (
        "bigquery-public-data.ga4_obfuscated_sample_ecommerce.events_*"
        in captured["sql"]
    )
    assert captured["config"]["query_parameters"] == [
        ("start", "STRING", "20210101"),
        ("end", "STRING", "20210121"),
        ("row_count", "INT64", 1000),
    ]
    assert captured["config"]["maximum_bytes_billed"] == 2**30


def test_check_refuses_an_unmanifested_parquet_file(folder):
    observed = ga4_slice.fetch(folder, lambda *args: ROWS)
    (folder / "manifest.json").write_text(json.dumps(observed))
    ga4_slice.fetch(folder, lambda *args: ROWS)
    (folder / "other.parquet").touch()
    with pytest.raises(ValueError, match="files"):
        ga4_slice.check(folder)
