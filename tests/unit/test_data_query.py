"""Regression coverage for the A4 query engine and its tool wrapper."""

import pytest

from features.data import DataExtension
from kernel.ports import Finished
from ports.duckdb import DuckDBEngine
from tests.blocks import blocks_harness, requests_at
from tests.data_agent import analyst_file, refusal, sql, tool_results
from tests.support import ScriptedModel, final, response


def test_query_ids_ignore_comments_but_preserve_literal_whitespace(tmp_path):
    engine = DuckDBEngine(tmp_path)

    def query(statement):
        return engine.query(statement, max_rows=10, timeout_s=5)

    original = query("SELECT 'a  b'")
    assert query("/* lead */ SELECT 'a  b'; -- end").query_id == original.query_id
    assert query("SELECT 'a b'").query_id != original.query_id


def test_provenance_resolves_views_and_ignores_cte_names(tmp_path):
    (tmp_path / "events.csv").write_text("id\n1\n")
    (tmp_path / "other.csv").write_text("id\n2\n")
    engine = DuckDBEngine(tmp_path)
    result = engine.query(
        "WITH other AS (SELECT * FROM main.EVENTS) SELECT * FROM other",
        max_rows=10,
        timeout_s=5,
    )
    assert result.rows == [[1]]
    assert result.tables == ["events"]


async def test_query_cannot_read_files_even_inside_data_folder(tmp_path):
    path = tmp_path / "events.csv"
    path.write_text("id\n1\n")
    engine = DuckDBEngine(tmp_path)
    extension = DataExtension(engine)
    assert (
        await refusal(extension, f"SELECT * FROM read_csv('{path}')") == "invalid_args"
    )
    with pytest.raises(Exception) as raised:
        engine.connection.execute("SELECT * FROM read_csv(?)", [str(path)])
    assert type(raised.value).__module__.startswith(("duckdb", "_duckdb"))
    assert (await sql(extension, "SELECT * FROM events"))["rows"] == [[1]]


def test_symlinked_data_file_is_outside_the_catalog(tmp_path):
    folder = tmp_path / "data"
    folder.mkdir()
    outside = tmp_path / "secret.csv"
    outside.write_text("id\n1\n")
    (folder / "linked.csv").symlink_to(outside)
    assert DuckDBEngine(folder).tables() == []


async def test_large_sql_results_go_through_outputs_and_replay_without_files(tmp_path):
    folder = tmp_path / "data"
    folder.mkdir()
    source = folder / "events.csv"
    source.write_text("id\n1\n")
    model = ScriptedModel(
        {
            ("llm:0",): response(
                calls=[("s", "sql", {"query": "SELECT repeat('a', 5000) FROM events"})]
            ),
            ("llm:1",): final("done"),
        }
    )
    agent = analyst_file(
        folder,
        extra="outputs: {limit_chars: 1000, head_chars: 200, tail_chars: 100}",
    )
    harness = blocks_harness(tmp_path, {"analyst": agent}, model, runtime="plain")
    done = await harness.run("analyst", "Read the data.", thread="t1")
    assert isinstance(done, Finished) and done.result.answer == "done"
    [shown] = tool_results(requests_at(model, ("llm:1",)), "sql")
    assert "call read_output" in shown and "a" * 5000 not in shown

    source.unlink()
    folder.rmdir()
    report = await harness.replay(done.run_id)
    assert report.first_divergence is None and report.live_calls == 0


def test_duckdb_read_only_transaction_protects_the_in_memory_catalog(tmp_path):
    engine = DuckDBEngine(tmp_path)
    connection = engine.connection
    with pytest.raises(Exception, match="read-only mode"):
        connection.execute("CREATE TABLE unexpected (id INTEGER)")
    result = engine.query("SELECT 1", max_rows=1, timeout_s=5)
    assert result.rows == [[1]]
