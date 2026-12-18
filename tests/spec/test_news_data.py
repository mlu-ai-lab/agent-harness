"""U72 (M3, #217): the synthetic news site with planted causes of a drop (ADR 0111).

`scripts/news_data.py`'s files and `truth.json` are fixed in its docstring and
ADR 0117: `traffic.csv` at one row per date, section, device, region and source;
`truth.json` names the metric, the slice, the start date, the planted drop, the
noise band and a reference query giving the slice's daily mean `before` and
`after` the start. The checks read the CSV with the standard library and run the
reference query on SQLite, so U72 needs no DuckDB (#219).
"""

import csv
import re
import sqlite3

import pytest

from tests.m3 import (
    DIMENSIONS,
    MEASURES,
    change,
    daily_means,
    middle_date,
    read_csv,
)
from tests.support import stub_xfail

pytestmark = stub_xfail("#217")

EMAIL = re.compile(r"[\w.+-]+@[\w.-]+")
# Numbers set aside for fiction: North America's 555-0100 to 555-0199, and
# Australia's 0491 570 xxx to 0491 579 xxx (ACMA's range for drama).
FICTION = re.compile(r"(555[ -]?01\d\d$)|((\+61 ?|0)491 ?57\d ?\d{3}$)")


def files(folder):
    return {p.name: p.read_bytes() for p in sorted(folder.iterdir())}


def by(dimension, value):
    return lambda row: row[dimension] == value


def test_U72_one_seed_writes_byte_identical_files_twice(tmp_path):
    from scripts.news_data import CAUSES, generate

    generate(7, None, tmp_path / "a")
    generate(7, None, tmp_path / "b")
    assert files(tmp_path / "a") == files(tmp_path / "b")
    cause = next(iter(CAUSES))
    generate(7, cause, tmp_path / "c")
    generate(7, cause, tmp_path / "d")
    assert files(tmp_path / "c") == files(tmp_path / "d")
    generate(8, cause, tmp_path / "e")
    assert files(tmp_path / "e") != files(tmp_path / "c")  # the seed matters


def test_U72_the_files_hold_traffic_by_every_dimension_over_the_fixed_range(
    news_data,
):
    data = news_data()
    rows = data.rows()
    assert set(DIMENSIONS) | set(MEASURES) | {"date"} <= set(rows[0])
    dates = sorted({r["date"] for r in rows})
    assert [dates[0], dates[-1]] == data.truth["range"]
    assert len(dates) >= 28  # enough days either side of a start date
    for dimension in DIMENSIONS:
        assert len({r[dimension] for r in rows}) >= 3, dimension
    for row in rows[:200]:
        assert all(float(row[m]) >= 0 for m in MEASURES)
    assert data.truth["cause"] is None and data.truth["drop"] == 0
    assert data.truth["slice"] is None


def test_U72_the_baseline_has_no_drop_beyond_its_noise_band(news_data):
    data = news_data()
    rows, noise, metric = data.rows(), data.truth["noise"], data.truth["metric"]
    start = data.truth["start"] or middle_date(rows)
    assert 0 < noise < 0.2
    for measure in ("sessions", "page_views", "clicks"):
        assert abs(change(rows, measure, start)) <= noise, measure
    for dimension in DIMENSIONS:
        for value in {r[dimension] for r in rows}:
            moved = change(rows, metric, start, by(dimension, value))
            assert abs(moved) <= noise, (dimension, value, moved)


def test_U72_the_cause_table_has_six_kinds_with_a_seasonal_dip_and_a_ratio(
    news_data,
):
    from scripts.news_data import CAUSES

    news_data()  # the generator runs before its table is read
    assert len(CAUSES) >= 6
    truths = {kind: news_data(kind).truth for kind in CAUSES}
    assert any(t["slice"] is None for t in truths.values())  # the seasonal dip
    assert any("/" in t["metric"] for t in truths.values())  # hides in a ratio


@pytest.mark.parametrize("index", range(8))
def test_U72_each_planted_cause_drops_its_metric_only_in_its_slice(news_data, index):
    from scripts.news_data import CAUSES

    news_data()
    kinds = list(CAUSES)
    if index >= len(kinds):
        return  # a shorter table than eight kinds checks each one it has
    data = news_data(kinds[index])
    truth, rows = data.truth, data.rows()
    metric, start, noise, drop = (
        truth["metric"],
        truth["start"],
        truth["noise"],
        truth["drop"],
    )
    assert truth["cause"] == kinds[index]
    assert drop >= 2 * noise  # a drop the noise can't hide
    where = truth["slice"]
    if where is None:  # not a fault: the whole site dips, every slice in proportion
        assert change(rows, metric, start) <= -(drop - noise)
        for dimension in DIMENSIONS:
            for value in {r[dimension] for r in rows}:
                before, after = daily_means(rows, metric, start, by(dimension, value))
                site_before, site_after = daily_means(rows, metric, start)
                share = (after / site_after) / (before / site_before) - 1
                assert abs(share) <= noise, (dimension, value, share)
        return
    dimension, value = where["dimension"], where["value"]
    assert dimension in DIMENSIONS
    assert change(rows, metric, start, by(dimension, value)) <= -(drop - noise)
    rest = {r[dimension] for r in rows} - {value}
    assert rest
    for other in rest:  # every other slice of that dimension holds
        moved = change(rows, metric, start, by(dimension, other))
        assert abs(moved) <= noise, (other, moved)
    days_before = [r for r in rows if r["date"] < start and r[dimension] == value]
    assert days_before  # the slice existed before the cause


@pytest.mark.parametrize("index", range(8))
def test_U72_the_reference_query_isolates_the_drop(news_data, index):
    from scripts.news_data import CAUSES

    news_data()
    kinds = list(CAUSES)
    if index >= len(kinds):
        return
    data = news_data(kinds[index])
    truth = data.truth
    with sqlite3.connect(":memory:") as db:
        for path in sorted(data.folder.glob("*.csv")):
            load(db, path)
        cursor = db.execute(truth["sql"])
        names = [d[0] for d in cursor.description]
        [row] = cursor.fetchall()
    found = dict(zip(names, row, strict=True))
    where = truth["slice"]
    keep = (lambda r: True) if where is None else by(where["dimension"], where["value"])
    before, after = daily_means(data.rows(), truth["metric"], truth["start"], keep)
    assert found["before"] == pytest.approx(before, rel=1e-6)
    assert found["after"] == pytest.approx(after, rel=1e-6)
    assert found["after"] / found["before"] - 1 <= -(truth["drop"] - truth["noise"])


def test_U72_the_checksum_covers_the_data_files(news_data):
    from scripts.news_data import checksum

    data = news_data()
    assert data.truth["checksum"] == checksum(data.folder)
    traffic = data.folder / "traffic.csv"
    traffic.write_bytes(traffic.read_bytes().replace(b"\n", b"\n ", 1))
    assert checksum(data.folder) != data.truth["checksum"]


def test_U72_user_level_fields_hold_only_fake_people(news_data):
    from scripts.news_data import CAUSES

    news_data()
    for data in [news_data(), news_data(next(iter(CAUSES)))]:
        seen_person = False
        for path in sorted(data.folder.glob("*.csv")):
            for row in read_csv(path):
                for column, value in row.items():
                    for email in EMAIL.findall(value):
                        seen_person = True
                        assert email.endswith("@example.com"), (path.name, email)
                    if "phone" in column.lower():
                        seen_person = True
                        assert FICTION.search(value.strip()), (path.name, value)
        assert seen_person  # something for the guardrails block to redact


def load(db, path):
    with path.open(newline="") as stream:
        reader = csv.reader(stream)
        header = next(reader)
        table = path.stem
        columns = ", ".join(f'"{c}"' for c in header)
        db.execute(f'CREATE TABLE "{table}" ({columns})')
        marks = ", ".join("?" for _ in header)
        db.executemany(
            f'INSERT INTO "{table}" VALUES ({marks})',
            ([_number(v) for v in row] for row in reader),
        )


def _number(value):
    for kind in (int, float):
        try:
            return kind(value)
        except ValueError:
            pass
    return value
