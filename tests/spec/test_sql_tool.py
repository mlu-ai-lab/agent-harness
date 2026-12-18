"""U74 (M3, #219): the data block's read-only `sql` tool over DuckDB (A4, ADR 0114).

The tool runs on `tiny_news` (a small news-shaped dataset the kit writes), so
#219 needn't wait for the synthetic generator (#217, ADR 0117); A3 and the evals
run on `news_data`. Refusals are `ToolFailure`s: `invalid_args` for anything but
one SELECT, `permanent` for a query past `timeout_s`.
"""

import re
import shutil

import pytest

from features.data import DataExtension
from kernel.ports import Finished
from tests.blocks import blocks_harness, requests_at
from tests.data_agent import (
    analyst_file,
    refusal,
    sql,
    tiny_news,
    tool_names,
    tool_results,
)
from tests.m3 import CountingEngine
from tests.support import ScriptedModel, final, response, stub_xfail

pytestmark = stub_xfail("#219")

TOTAL = "SELECT sum(sessions) AS sessions FROM traffic"
WRITES = [
    "INSERT INTO traffic VALUES ('2026-12-01', 'news', 'desktop', 'search', 1, 1)",
    "UPDATE traffic SET sessions = 0",
    "DELETE FROM traffic",
    "CREATE TABLE stolen AS SELECT * FROM traffic",
    "DROP VIEW traffic",
    "COPY traffic TO 'copied.csv'",
    "ATTACH 'other.duckdb' AS other",
    "INSTALL httpfs",
    "LOAD httpfs",
    "SET enable_external_access = true",
    "PRAGMA enable_profiling",
    "EXPORT DATABASE 'exported'",
    "SELECT 1; DELETE FROM traffic",
]


def engine(folder):
    from ports.duckdb import DuckDBEngine

    return DuckDBEngine(folder)


def expected_total(folder):
    import csv

    with (folder / "traffic.csv").open(newline="") as stream:
        return sum(int(r["sessions"]) for r in csv.DictReader(stream))


async def test_U74_a_select_returns_a_citable_result(tmp_path):
    folder = tiny_news(tmp_path / "data")
    extension = DataExtension(engine(folder))
    result = await sql(extension, TOTAL)
    assert set(result) == {
        "query_id",
        "tables",
        "at",
        "columns",
        "rows",
        "row_count",
        "truncated",
    }
    assert re.fullmatch(r"[0-9a-f]{8,64}", result["query_id"])
    assert result["tables"] == ["traffic"]
    assert re.fullmatch(
        r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d+)?(Z|\+00:00)", result["at"]
    )
    assert result["columns"] == ["sessions"]
    assert result["rows"] == [[expected_total(folder)]]
    assert (result["row_count"], result["truncated"]) == (1, False)
    joined = await sql(
        extension,
        "SELECT s.desk, sum(t.clicks) AS clicks FROM traffic t"
        " JOIN sections s USING (section) GROUP BY s.desk ORDER BY s.desk",
    )
    assert sorted(joined["tables"]) == ["sections", "traffic"]
    assert [row[0] for row in joined["rows"]] == ["Arts", "City", "Sport"]


async def test_U74_the_query_id_follows_the_sql_and_the_files(tmp_path):
    folder = tiny_news(tmp_path / "data")
    first = await sql(DataExtension(engine(folder)), TOTAL)
    spaced = await sql(
        DataExtension(engine(folder)),
        "SELECT   sum(sessions)  AS sessions\n  FROM traffic ",
    )
    assert spaced["query_id"] == first["query_id"]  # whitespace aside
    other = await sql(
        DataExtension(engine(folder)), "SELECT max(sessions) AS sessions FROM traffic"
    )
    assert other["query_id"] != first["query_id"]
    copy = shutil.copytree(folder, tmp_path / "copy")
    assert (await sql(DataExtension(engine(copy)), TOTAL))["query_id"] == first[
        "query_id"
    ]
    traffic = copy / "traffic.csv"
    traffic.write_text(traffic.read_text().replace(",101,", ",102,", 1))
    changed = await sql(DataExtension(engine(copy)), TOTAL)
    assert changed["query_id"] != first["query_id"]  # same SQL, other data


@pytest.mark.parametrize("statement", WRITES)
async def test_U74_anything_but_one_select_is_invalid_args_and_changes_nothing(
    tmp_path, statement
):
    folder = tiny_news(tmp_path / "data")
    before = {p.name: p.read_bytes() for p in folder.iterdir()}
    extension = DataExtension(engine(folder))
    assert await refusal(extension, statement) == "invalid_args"
    assert (await sql(extension, TOTAL))["rows"] == [[expected_total(folder)]]
    assert {p.name: p.read_bytes() for p in folder.iterdir()} == before
    assert sorted(p.name for p in tmp_path.iterdir()) == ["data"]  # nothing written


@pytest.mark.parametrize(
    "reader",
    [
        "SELECT * FROM read_csv('{outside}')",
        "SELECT * FROM '{outside}'",
        "SELECT * FROM read_text('{outside}')",
        "SELECT * FROM read_parquet('https://example.com/data.parquet')",
        "SELECT * FROM 'https://example.com/data.csv'",
    ],
)
async def test_U74_a_file_outside_the_folder_or_a_url_is_refused(tmp_path, reader):
    folder = tiny_news(tmp_path / "data")
    outside = tmp_path / "secret.csv"
    outside.write_text("secret\nSENTINEL-outside-the-folder\n")
    extension = DataExtension(engine(folder))
    kind = await refusal(extension, reader.format(outside=outside))
    assert kind == "invalid_args"


async def test_U74_more_than_max_rows_come_back_cut_with_the_full_count(tmp_path):
    folder = tiny_news(tmp_path / "data")
    extension = DataExtension(engine(folder), max_rows=5)
    result = await sql(extension, "SELECT * FROM traffic ORDER BY date, section")
    assert len(result["rows"]) == 5
    assert (result["row_count"], result["truncated"]) == (300, True)
    small = await sql(extension, "SELECT DISTINCT section FROM traffic ORDER BY 1")
    assert (len(small["rows"]), small["row_count"], small["truncated"]) == (3, 3, False)


async def test_U74_a_query_past_timeout_s_is_permanent(tmp_path):
    folder = tiny_news(tmp_path / "data")
    extension = DataExtension(engine(folder), timeout_s=0.5)
    slow = (
        "SELECT sum(a.sessions * b.sessions * c.sessions * d.sessions) AS s"
        " FROM traffic a, traffic b, traffic c, traffic d"
    )
    assert await refusal(extension, slow) == "permanent"
    assert (await sql(extension, TOTAL))["rows"] == [[expected_total(folder)]]


def script():
    return {
        ("llm:0",): response(calls=[("call_0", "sql", {"query": TOTAL})]),
        ("llm:1",): final("summed"),
    }


async def test_U74_the_data_key_turns_the_block_on_and_a_replay_calls_no_duckdb(
    tmp_path,
):
    folder = tiny_news(tmp_path / "data")
    files = {"analyst": analyst_file(folder), "plain": PLAIN}
    model = ScriptedModel(script())
    counting = CountingEngine(engine(folder))
    harness = blocks_harness(
        tmp_path,
        files,
        model,
        runtime="plain",
        extensions={"analyst": [DataExtension(counting)]},
    )
    assert tool_names(harness, "analyst")["sql"] == "read"
    assert "sql" not in tool_names(harness, "plain")  # no data: key, no tool
    done = await harness.run("analyst", "Sum the sessions.", thread="t1")
    assert isinstance(done, Finished) and done.result.answer == "summed"
    [result] = tool_results(requests_at(model, ("llm:1",)), "sql")
    assert result["rows"] == [[expected_total(folder)]]
    assert len(counting.queries) == 1
    report = await harness.replay(done.run_id)
    assert report.first_divergence is None and report.live_calls == 0
    assert len(counting.queries) == 1  # served from the recording


async def test_U74_the_harness_builds_the_block_from_the_agent_file(tmp_path):
    folder = tiny_news(tmp_path / "data")
    model = ScriptedModel(script())
    harness = blocks_harness(
        tmp_path, {"analyst": analyst_file(folder)}, model, runtime="plain"
    )
    done = await harness.run("analyst", "Sum the sessions.", thread="t1")
    assert isinstance(done, Finished) and done.result.answer == "summed"
    [result] = tool_results(requests_at(model, ("llm:1",)), "sql")
    assert result["rows"] == [[expected_total(folder)]]
    assert harness.explain()  # the block shows in what the harness built


PLAIN = "---\ndescription: Answers without data\n---\nYou answer.\n"
