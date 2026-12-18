"""U73 (M3, #218): the real-data demo's slice of Google's public GA4 sample (ADR 0111).

`scripts/ga4_slice.py` writes and checks a manifest (dataset, dates, columns, row
count, files, sha256) beside the slice in `examples/data_agent/ga4/`, with a
licence note. If the dataset's terms don't allow committing the slice, only the
manifest is committed and the nightly job fetches the slice into the folder;
either way the checks run on whatever slice the folder holds, and otherwise on
a tiny synthetic file in the GA4 schema (`tests.m3.tiny_ga4`).
"""

import json

import pytest

from tests.m3 import ROOT, is_ga4_column, tiny_ga4
from tests.support import stub_xfail

GA4 = ROOT / "examples" / "data_agent" / "ga4"
DATASET = "bigquery-public-data.ga4_obfuscated_sample_ecommerce"
DATA = (".parquet", ".csv")


def slice_files(folder):
    return sorted(p for p in folder.iterdir() if p.suffix in DATA)


@stub_xfail("#218")
def test_U73_a_manifest_describes_its_files_and_catches_a_changed_byte(tmp_path):
    from scripts.ga4_slice import check, write_manifest

    folder = tmp_path / "ga4"
    path = tiny_ga4(folder)
    written = write_manifest(
        folder, dataset=DATASET, start="2021-01-01", end="2021-01-02"
    )
    on_disk = json.loads((folder / "manifest.json").read_text())
    assert written == on_disk
    assert on_disk["dataset"] == DATASET
    assert (on_disk["start"], on_disk["end"]) == ("2021-01-01", "2021-01-02")
    assert on_disk["row_count"] == 4
    assert on_disk["files"] == ["events.csv"]
    assert on_disk["columns"][:3] == ["event_date", "event_name", "user_pseudo_id"]
    assert len(on_disk["sha256"]) == 64
    assert check(folder) == on_disk
    path.write_bytes(path.read_bytes().replace(b"Canada", b"Kanada"))
    with pytest.raises(ValueError, match="sha256"):
        check(folder)


@stub_xfail("#218")
def test_U73_a_column_beyond_the_public_samples_is_refused(tmp_path):
    from scripts.ga4_slice import check, write_manifest

    folder = tmp_path / "ga4"
    path = tiny_ga4(folder)
    write_manifest(folder, dataset=DATASET, start="2021-01-01", end="2021-01-02")
    lines = path.read_text().splitlines()
    lines = [lines[0] + ",customer_email"] + [line + ",x" for line in lines[1:]]
    path.write_text("\n".join(lines) + "\n")
    write_manifest(folder, dataset=DATASET, start="2021-01-01", end="2021-01-02")
    with pytest.raises(ValueError, match="customer_email"):
        check(folder)


@stub_xfail("#218")
def test_U73_the_committed_or_fetched_slice_matches_its_manifest():
    from scripts.ga4_slice import check

    if not (GA4 / "manifest.json").is_file():  # as a T0 stub would (ADR 0117)
        raise NotImplementedError("#218: examples/data_agent/ga4/manifest.json")
    # A committed (or fetched) slice is checked byte for byte; with only the
    # manifest committed, its own fields are.
    if slice_files(GA4):
        manifest = check(GA4)
    else:
        manifest = json.loads((GA4 / "manifest.json").read_text())
    assert manifest["row_count"] > 0 and manifest["files"]
    assert manifest["dataset"] == DATASET
    assert all(is_ga4_column(c) for c in manifest["columns"]), manifest["columns"]
    notes = [
        p for p in GA4.iterdir() if p.stem.upper() in {"LICENCE", "LICENSE", "NOTICE"}
    ]
    assert notes, "a licence note sits beside the slice or manifest"
    text = notes[0].read_text()
    assert "ga4_obfuscated_sample_ecommerce" in text and "http" in text


@stub_xfail("#218")
def test_U73_the_same_sql_tool_reads_the_slice(tmp_path):
    from features.data import DataExtension
    from ports.duckdb import DuckDBEngine
    from tests.data_agent import run_sql

    folder = GA4 if GA4.is_dir() and slice_files(GA4) else tmp_path / "ga4"
    if folder != GA4:
        tiny_ga4(folder)
    extension = DataExtension(DuckDBEngine(folder))
    table = DuckDBEngine(folder).tables()[0]
    result = run_sql(
        extension,
        f"SELECT event_name, count(*) AS n FROM {table} GROUP BY event_name ORDER BY n DESC",
    )
    assert result["row_count"] >= 1 and result["columns"] == ["event_name", "n"]
    assert result["tables"] == [table]
