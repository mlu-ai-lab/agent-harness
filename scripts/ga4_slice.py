"""Fetch and verify the nightly-only public GA4 sample (ADR 0111, #218).

Run with `just ga4-slice`. The manifest fixes the source, inclusive dates,
projection and expected count. Once pinned, its SHA-256 covers the raw CSV
bytes in filename order.
"""

import argparse
import csv
import hashlib
import json
import os
import re
from collections.abc import Callable, Iterable
from datetime import date
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from ports.bigquery import COLUMNS, DATASET, ga4_rows

_FOLDER = Path("examples/data_agent/ga4")
_COLUMNS = frozenset(COLUMNS) | {
    "user_pseudo_id",
    "geo_country",
    "traffic_source_source",
    "ecommerce_purchase_revenue_in_usd",
}
_FILE = "events.csv"
_CREDENTIAL = "GA4_BIGQUERY_CREDENTIALS"


def _dates(start: str, end: str) -> tuple[str, str]:
    first, last = date.fromisoformat(start), date.fromisoformat(end)
    if not date(2020, 11, 1) <= first <= last <= date(2021, 1, 31):
        raise ValueError("start and end must be within the public GA4 sample dates")
    return first.strftime("%Y%m%d"), last.strftime("%Y%m%d")


def _describe(
    folder: Path, *, dataset: str, start: str, end: str, validate: bool = False
) -> dict[str, Any]:
    first, last = _dates(start, end)
    files = sorted(
        p
        for p in folder.iterdir()
        if p.suffix.lower() in {".csv", ".parquet"} and p.is_file()
    )
    if not files:
        raise ValueError("files: expected at least one CSV")
    columns = None
    row_count = 0
    digest = hashlib.sha256()
    for path in files:
        if path.suffix.lower() != ".csv":
            raise ValueError(f"files: unexpected data format in {path.name}")
        data = path.read_bytes()
        digest.update(data)
        with StringIO(data.decode("utf-8"), newline="") as stream:
            reader = csv.reader(stream, strict=True)
            header = next(reader, [])
            if not header or len(set(header)) != len(header):
                raise ValueError(f"columns: missing or duplicate names in {path.name}")
            if columns is not None and columns != header:
                raise ValueError(f"columns: inconsistent schema in {path.name}")
            columns = header
            if validate:
                extra = set(header) - _COLUMNS
                if extra:
                    raise ValueError(
                        f"columns: outside the GA4 projection: {sorted(extra)}"
                    )
                if "event_date" not in header:
                    raise ValueError("columns: missing event_date")
            date_column = header.index("event_date") if validate else 0
            for row in reader:
                if len(row) != len(header):
                    raise ValueError(f"columns: row width differs in {path.name}")
                if validate:
                    event_date = row[date_column]
                    if (
                        not re.fullmatch("[0-9]{8}", event_date)
                        or not first <= event_date <= last
                    ):
                        raise ValueError(
                            f"event_date outside manifest dates in {path.name}"
                        )
                    date.fromisoformat(event_date)
                row_count += 1
    return {
        "dataset": dataset,
        "start": start,
        "end": end,
        "columns": columns,
        "row_count": row_count,
        "files": [path.name for path in files],
        "sha256": digest.hexdigest(),
    }


def write_manifest(
    folder: Path, *, dataset: str, start: str, end: str
) -> dict[str, Any]:
    """Describe the data files in `folder` in `folder/manifest.json`; return it."""
    manifest = _describe(folder, dataset=dataset, start=start, end=end)
    (folder / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    return manifest


def _manifest(folder: Path) -> dict[str, Any]:
    manifest = json.loads((folder / "manifest.json").read_text())
    if manifest.get("dataset") != DATASET:
        raise ValueError("dataset: expected the public GA4 sample")
    if type(manifest.get("row_count")) is not int or manifest["row_count"] <= 0:
        raise ValueError("row_count: expected a positive integer")
    checksum = manifest["sha256"]
    if checksum is not None and (
        not isinstance(checksum, str) or not re.fullmatch("[0-9a-f]{64}", checksum)
    ):
        raise ValueError("sha256: expected 64 lowercase hexadecimal digits")
    return manifest


def _match(
    folder: Path, manifest: dict[str, Any], *, require_digest: bool
) -> dict[str, Any]:
    observed = _describe(
        folder,
        dataset=manifest["dataset"],
        start=manifest["start"],
        end=manifest["end"],
        validate=True,
    )
    for field in ("columns", "files", "row_count", "sha256"):
        if field == "sha256" and not require_digest:
            continue
        if observed[field] != manifest[field]:
            raise ValueError(f"{field}: fetched slice differs from manifest")
    return observed


def check(folder: Path) -> dict[str, Any]:
    """The manifest, once the data files match it; ValueError naming what differs."""
    manifest = _manifest(folder)
    _match(folder, manifest, require_digest=True)
    return manifest


def fetch(
    folder: Path,
    read_rows: Callable[[str, str, int], Iterable[tuple[str | None, ...]]],
) -> dict[str, Any]:
    """Stage and verify a fetch. Publish only when its checksum is already pinned."""
    manifest = _manifest(folder)
    first, last = _dates(manifest["start"], manifest["end"])
    if manifest.get("columns") != list(COLUMNS) or manifest.get("files") != [_FILE]:
        raise ValueError(
            "columns or files: manifest differs from the nightly projection"
        )
    pinned = manifest["sha256"] is not None
    with TemporaryDirectory(dir=folder) as scratch:
        staged = Path(scratch)
        with (staged / _FILE).open("w", encoding="utf-8", newline="") as stream:
            writer = csv.writer(stream, lineterminator="\n")
            writer.writerow(COLUMNS)
            writer.writerows(read_rows(first, last, manifest["row_count"]))
        observed = _match(staged, manifest, require_digest=pinned)
        if pinned:
            (staged / _FILE).replace(folder / _FILE)
    return observed


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=_FOLDER)
    args = parser.parse_args()
    credentials = os.environ.get(_CREDENTIAL)
    if not credentials:
        print(f"GA4 fetch skipped. Set {_CREDENTIAL} from a personal BigQuery project.")
        return

    def read_rows(start: str, end: str, count: int) -> Iterable[tuple[str | None, ...]]:
        return ga4_rows(credentials, start, end, count)

    observed = fetch(args.out, read_rows)
    if _manifest(args.out)["sha256"] is not None:
        check(args.out)
        print("GA4 slice verified and available for DuckDB.")
    else:
        print("GA4 demo skipped until the manifest checksum is pinned.")
    print(f"GA4 observation {json.dumps(observed)}")


if __name__ == "__main__":
    main()
