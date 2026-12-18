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
`noise` (an upper bound on how much an unaffected slice's daily mean moves between
before and after `start`, as a fraction), `range` ([first, last] ISO dates),
`sql` (one query, in the SQL DuckDB and SQLite share, over the files as tables
named by their stems, giving one row with the columns `before` and `after`: the
metric's daily mean in the slice before and from `start`) and `checksum`
(`checksum(out)`, over every data file but `truth.json`).

It lives in `scripts/`, outside `examples/`, as `recommender_data.py` does (G6).
"""

import argparse
import csv
import hashlib
import json
import random
from dataclasses import dataclass
from datetime import date, timedelta
from itertools import product
from pathlib import Path
from typing import Any

SEED = 7
START, END = date(2026, 10, 4), date(2026, 11, 28)
BASELINE_SPLIT = date(2026, 11, 1)
DIMENSIONS = {
    "section": ("world", "culture", "sport"),
    "device": ("desktop", "mobile", "tablet"),
    "region": ("north", "central", "south"),
    "source": ("direct", "newsletter", "referral"),
}
TRAFFIC_COUNTS = ("sessions", "page_views", "users")
MEASURES = (*TRAFFIC_COUNTS, "impressions", "clicks")
# Every comparison window contains whole weeks. With daily multipliers from
# 98 to 102, unaffected counts drift by at most 102/98 - 1, plus rounding.
NOISE = 0.05


@dataclass(frozen=True)
class Cause:
    metric: str
    start: date
    percent: int
    slice: tuple[str, str] | None = None
    counts: tuple[str, ...] = MEASURES


CAUSES = {
    "tracking_break": Cause(
        "sessions", date(2026, 10, 25), 60, ("device", "mobile"), TRAFFIC_COUNTS
    ),
    "source_off": Cause("sessions", BASELINE_SPLIT, 75, ("source", "newsletter")),
    "regional_outage": Cause("users", date(2026, 11, 8), 80, ("region", "south")),
    "publishing_stop": Cause(
        "page_views", date(2026, 10, 18), 65, ("section", "sport")
    ),
    "referral_links": Cause("sessions", date(2026, 11, 8), 45, ("source", "referral")),
    "lower_ctr": Cause("clicks/impressions", BASELINE_SPLIT, 50, ("device", "tablet")),
    "seasonal_dip": Cause("sessions", date(2026, 11, 15), 30),
}


def _write_traffic(out: Path, rng: random.Random, cause: Cause | None) -> None:
    slices = [
        (dict(zip(DIMENSIONS, values, strict=True)), rng.randint(2, 8))
        for values in product(*DIMENSIONS.values())
    ]
    days = (END - START).days + 1
    with out.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(
            stream, ("date", *DIMENSIONS, *MEASURES), lineterminator="\n"
        )
        writer.writeheader()
        for offset in range(days):
            day = START + timedelta(days=offset)
            day_text = day.isoformat()
            weekday_weight = 4 if day.weekday() >= 5 else 5
            for dimensions, weight in slices:
                sessions = weekday_weight * weight * rng.randint(98, 102)
                page_views = 2 * sessions
                impressions = 3 * page_views
                measures = {
                    "sessions": sessions,
                    "page_views": page_views,
                    "users": 3 * sessions // 4,
                    "impressions": impressions,
                    "clicks": impressions // 20,
                }
                if (
                    cause is not None
                    and day >= cause.start
                    and (
                        cause.slice is None
                        or dimensions[cause.slice[0]] == cause.slice[1]
                    )
                ):
                    _plant(measures, cause)
                writer.writerow({"date": day_text, **dimensions, **measures})


def _plant(measures: dict[str, int], cause: Cause) -> None:
    remaining_percent = 100 - cause.percent
    _, _, denominator = cause.metric.partition("/")
    if denominator:
        # Show more article links in the same sessions while clicks stay flat.
        measures[denominator] = measures[denominator] * 100 // remaining_percent
    else:
        for count in cause.counts:
            measures[count] = measures[count] * remaining_percent // 100


def _write_subscribers(out: Path, rng: random.Random) -> None:
    first_names = ("Bramble", "Finch", "Juniper", "Pip")
    surnames = ("Fernpage", "Inkleaf", "Quillbrook", "Storymere")
    people = list(product(first_names, surnames))
    rng.shuffle(people)
    with out.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream, lineterminator="\n")
        writer.writerow(("subscriber_id", "name", "email", "phone"))
        for index, (first, last) in enumerate(people):
            writer.writerow(
                (
                    f"subscriber-{index:03d}",
                    f"{first} {last}",
                    f"{first}.{last}@example.com".lower(),
                    f"+1-202-555-01{index:02d}",
                )
            )


def _reference_sql(metric: str, start: str, slice_: dict[str, str] | None) -> str:
    numerator, _, denominator = metric.partition("/")
    aggregate = f"SUM({numerator})"
    if denominator:
        aggregate = f"1.0 * {aggregate} / SUM({denominator})"
    # Identifiers and values here come only from the generator's fixed tables.
    where = f"WHERE {slice_['dimension']} = '{slice_['value']}'\n    " if slice_ else ""
    return f"""WITH daily AS (
    SELECT date, {aggregate} AS metric_value
    FROM traffic
    {where}GROUP BY date
)
SELECT AVG(CASE WHEN date < '{start}' THEN metric_value END) AS "before",
       AVG(CASE WHEN date >= '{start}' THEN metric_value END) AS "after"
FROM daily"""


def generate(seed: int, cause: str | None, out: Path) -> dict[str, Any]:
    """Write one dataset to `out` and return its truth (as `truth.json` holds it)."""
    if cause is not None and cause not in CAUSES:
        raise ValueError(f"Unknown cause {cause!r}. Choose from {', '.join(CAUSES)}.")
    planted = CAUSES[cause] if cause is not None else None
    rng = random.Random(seed)
    out.mkdir(parents=True, exist_ok=True)
    _write_traffic(out / "traffic.csv", rng, planted)
    _write_subscribers(out / "subscribers.csv", rng)

    metric = planted.metric if planted else "sessions"
    start = (planted.start if planted else BASELINE_SPLIT).isoformat()
    slice_ = (
        dict(zip(("dimension", "value"), planted.slice, strict=True))
        if planted and planted.slice
        else None
    )
    truth = {
        "seed": seed,
        "cause": cause,
        "metric": metric,
        "slice": slice_,
        "start": start,
        "drop": planted.percent / 100 if planted else 0,
        "noise": NOISE,
        "range": [START.isoformat(), END.isoformat()],
        "sql": _reference_sql(metric, start, slice_),
        "checksum": checksum(out),
    }
    (out / "truth.json").write_text(
        json.dumps(truth, indent=2) + "\n", encoding="utf-8", newline="\n"
    )
    return truth


def checksum(folder: Path) -> str:
    """The sha256 of the sorted filenames and file digests, excluding truth.json."""
    digest = hashlib.sha256()
    for path in sorted(folder.iterdir()):
        if path.is_file() and path.name != "truth.json":
            digest.update(path.name.encode("utf-8"))
            digest.update(b"\0")
            with path.open("rb") as stream:
                digest.update(hashlib.file_digest(stream, "sha256").digest())
    return digest.hexdigest()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--seed", type=int, default=SEED)
    parser.add_argument("--cause", choices=CAUSES)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    generate(args.seed, args.cause, args.out)
