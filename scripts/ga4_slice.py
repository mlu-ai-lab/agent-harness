"""The real-data demo's slice of Google's public GA4 sample (#218, ADR 0111):
`bigquery-public-data.ga4_obfuscated_sample_ecommerce`, the obfuscated
merchandise-store events, flattened to the columns the demo needs.

    uv run python scripts/ga4_slice.py --start 2021-01-01 --end 2021-01-21 --out examples/data_agent/ga4

Run by hand. The slice (if the dataset's terms allow committing it) and its
`manifest.json` sit in `examples/data_agent/ga4/` beside a licence note. The
manifest holds `dataset`, `start` and `end` (ISO dates), `columns`, `row_count`,
`files` and `sha256` (over the data files, by sorted name). Flattened columns
join the export schema's nested names with "_" (`device.category` becomes
`device_category`, `event_params` keys become `param_<key>`) (ADR 0117).
"""

from pathlib import Path
from typing import Any


def write_manifest(
    folder: Path, *, dataset: str, start: str, end: str
) -> dict[str, Any]:
    """Describe the data files in `folder` in `folder/manifest.json`; return it."""
    raise NotImplementedError("#218: ga4_slice.write_manifest")


def check(folder: Path) -> dict[str, Any]:
    """The manifest, once the data files match it; ValueError naming what differs."""
    raise NotImplementedError("#218: ga4_slice.check")
