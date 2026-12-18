"""Synthetic data for a fictional news site, with one planted cause of a drop (#217,
ADR 0111). The M3 eval cases and the data agent run on it; no company data.

    uv run python scripts/news_data.py --seed 7 --cause source_off --out <folder>

`generate(seed, cause, out)` writes CSV files to `out` plus `truth.json`, over a
fixed date range. Seeded: two runs with the same seed and cause write
byte-identical files. Files (ADR 0117):

- `traffic.csv`: one row per date, section, device, region and source, with
  `sessions`, `page_views`, `users`, `impressions` and `clicks` (article links
  shown and clicked).
- `subscribers.csv` (or any other user-level file): fake people only, with names,
  `example.com` addresses and fiction-range phone numbers (555-01xx, or
  Australia's 0491 570 xxx), so the guardrails block has something to redact.

`CAUSES` maps each cause kind to how it is planted: a known reason for a drop in
a target metric from a start date, only in one slice (a tracking break on one
device, a marketing source switched off, an outage in one region, a section that
stopped publishing, a referral partner that changed its links), one that hides
in a ratio metric, and a seasonal dip that is not a fault (every slice drops in
proportion). `cause=None` is a baseline with noise and no drop.

`truth.json` holds `seed`, `cause` (the kind or null), `metric` (a measure
column, or "<a>/<b>" for a ratio of two), `slice` ({dimension, value}, or null
for the whole site), `start` (ISO date; for the baseline, the date the checks
split the range at), `drop` (the planted fractional drop, 0 for the baseline),
`noise` (the most any unaffected slice's daily mean of the metric moves between
before and after `start`, as a fraction), `range` ([first, last] ISO dates),
`sql` (one query, in the SQL DuckDB and SQLite share, over the files as tables
named by their stems, giving one row with the columns `before` and `after`: the
metric's daily mean in the slice before and from `start`) and `checksum`
(`checksum(out)`, over every data file but `truth.json`).

It lives in `scripts/`, outside `examples/`, as `recommender_data.py` does (G6).
"""

from pathlib import Path
from typing import Any

# cause kind -> how it is planted (dimension, value, metric, size, ...)
CAUSES: dict[str, Any] = {}


def generate(seed: int, cause: str | None, out: Path) -> dict[str, Any]:
    """Write one dataset to `out` and return its truth (as `truth.json` holds it)."""
    raise NotImplementedError("#217: news_data.generate")


def checksum(folder: Path) -> str:
    """The sha256 of every data file in `folder` but `truth.json`, by sorted name."""
    raise NotImplementedError("#217: news_data.checksum")
