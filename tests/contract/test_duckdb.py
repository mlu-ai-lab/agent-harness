"""DQ1 (M3, #219): the DuckDB engine, pinned (A4, ADR 0114).

Fixed files in `tests/contract/data/duckdb/` (a CSV of events, a Parquet file of
items with a DECIMAL price) give pinned results for fixed queries: dates come
back as ISO 8601 strings, decimals as JSON numbers, nulls as null (ADR 0117). A
DuckDB bump that changes one fails here. The read-only refusals also hold in
DuckDB itself: each refused statement that would write a file, reach out or
change a setting, run straight on the engine's configured
`connection`, past the parser check, fails and changes nothing.
"""

import shutil
from pathlib import Path

import pytest

from ports.duckdb import DuckDBEngine
from tests.support import stub_xfail

pytestmark = stub_xfail("#219")

FILES = Path(__file__).parent / "data" / "duckdb"

PINNED = [
    (
        "SELECT event_id, day, region FROM events ORDER BY event_id",
        ["event_id", "day", "region"],
        [
            [1, "2026-11-01", "north"],
            [2, "2026-11-15", None],
            [3, "2026-12-02", "south"],
            [4, "2026-12-20", "north"],
        ],
        {"events"},
    ),
    (
        "SELECT CAST(date_trunc('month', day) AS DATE) AS month, count(*) AS n"
        " FROM events GROUP BY 1 ORDER BY 1",
        ["month", "n"],
        [["2026-11-01", 2], ["2026-12-01", 2]],
        {"events"},
    ),
    (
        "SELECT sum(price) AS total, min(price) AS cheapest FROM items",
        ["total", "cheapest"],
        [[148.49, 8.5]],
        {"items"},
    ),
    (
        "SELECT count(*) AS rows, count(region) AS with_region, sum(amount) AS amount FROM events",
        ["rows", "with_region", "amount"],
        [[4, 3, 20.75]],
        {"events"},
    ),
    (
        "SELECT e.event_id, i.name, i.price FROM events e JOIN items i USING (item_id)"
        " WHERE e.amount IS NULL OR e.amount > 5 ORDER BY e.event_id",
        ["event_id", "name", "price"],
        [[1, "Lamp", 19.99], [2, "Mug", 8.5], [4, "Desk", 120.0]],
        {"events", "items"},
    ),
]
REFUSED = [
    "INSERT INTO items VALUES ('d', 'Chair', 45.00)",
    "COPY items TO '{tmp}/copied.csv'",
    "COPY items TO '{folder}/events.csv'",  # over a data file, inside the folder
    "EXPORT DATABASE '{folder}/exported'",
    "ATTACH '{tmp}/other.duckdb' AS other",
    "INSTALL httpfs",
    "LOAD httpfs",
    "SET enable_external_access = true",
    "SELECT * FROM read_csv('{outside}')",
    "SELECT * FROM read_csv('https://example.com/data.csv')",
]


@pytest.fixture
def folder(tmp_path):
    return shutil.copytree(FILES, tmp_path / "files")


def test_DQ1_one_view_per_file(folder):
    assert sorted(DuckDBEngine(folder).tables()) == ["events", "items"]


@pytest.mark.parametrize(
    ("sql", "columns", "rows", "tables"), PINNED, ids=range(len(PINNED))
)
def test_DQ1_fixed_queries_give_pinned_results(folder, sql, columns, rows, tables):
    result = DuckDBEngine(folder).query(sql, max_rows=100, timeout_s=10)
    assert result.columns == columns
    assert result.rows == rows
    assert (result.row_count, result.truncated) == (len(rows), False)
    assert set(result.tables) == tables


@pytest.mark.parametrize("statement", REFUSED)
def test_DQ1_duckdb_itself_refuses_what_the_parser_refuses(folder, tmp_path, statement):
    outside = tmp_path / "outside.csv"
    outside.write_text("secret\nSENTINEL\n")
    engine = DuckDBEngine(folder)
    sql = statement.format(tmp=tmp_path, folder=folder, outside=outside)
    with pytest.raises(ValueError):
        engine.query(sql, max_rows=10, timeout_s=10)  # the parser check
    before = {p.name: p.read_bytes() for p in folder.iterdir()}
    with pytest.raises(Exception) as raised:
        engine.connection.execute(sql).fetchall()
    assert type(raised.value).__module__.startswith(("duckdb", "_duckdb"))
    assert {p.name: p.read_bytes() for p in folder.iterdir()} == before
    assert sorted(p.name for p in tmp_path.iterdir()) == ["files", "outside.csv"]
    assert engine.query(
        "SELECT count(*) AS n FROM items", max_rows=10, timeout_s=10
    ).rows == [[3]]
