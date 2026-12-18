"""Regression tests for the F10 checker and its tool-loop integration."""

import json

import pytest

from agents.harness import Harness
from agents.toolloop import ToolLoopBrain
from contract.data import MetricDefinition, QueryResult
from features.citations import CitationGrader, check_citations
from features.data import DataExtension
from kernel.brain import Pins
from kernel.effects import EffectResult
from kernel.ports import Finished
from ports.duckdb import DuckDBEngine
from tests.data_agent import analyst_file, tiny_news
from tests.m3 import CountingEngine, effect, run_record
from tests.support import ScriptedModel, final, response, text

REF = "[q:abc123]"


def query(*cells):
    return QueryResult(
        query_id="abc123",
        tables=["traffic"],
        at="2026-12-18T09:30:00Z",
        columns=["value"],
        rows=[[cell] for cell in cells],
        row_count=len(cells),
        truncated=False,
    )


def check(answer, *cells, task="", metrics=()):
    result = query(*cells)
    return check_citations(
        answer, {result.query_id: result}, task=task, metrics=metrics
    )


def test_exact_rounding_and_numeric_cells_only():
    answer = f"\u2212$1,234.50{REF}, +.5{REF}, 75.0%{REF}, 2.68{REF}, 01{REF}"
    assert not check(answer, -1234.5, 0.5, 0.7497, 2.675, 1)
    assert check(f"100%{REF}", 100)
    assert check(f"2.67{REF}", 2.675)
    assert check(f"1{REF}", True, "1", [1], {"value": 1})
    assert check(f"$5{REF}", -5)
    assert not check(f"- 5{REF}\n- -1{REF}", 5, -1)


@pytest.mark.parametrize(
    "spelling",
    [
        "1e3",
        "1.2.3",
        "1,23",
        "1/2",
        "1:2",
        "0x10",
        "²",
        "Ⅳ",
        "\uff11\uff12",
        "1\u202f234",
        "1k",
        "1 million",
        "1‰",
        "($1)",
        "\uff0d1",
        "1\uff05",
        "minus 1",
        "one hundred and thirty",
    ],
)
def test_unsupported_numerals_cannot_match_smaller_cells(spelling):
    assert check(f"{spelling}{REF}", 1, 2, 3, 4, 10, 12, 23, 234)


def test_markers_are_local_and_cannot_split_a_number_or_hide_a_unit():
    assert check(f"1{REF}2{REF}", 1, 2)
    assert check(f"1{REF}%", 1)
    assert check(f"1{REF} million", 1)
    assert check(f"1{REF} K", 1)
    assert check(f"1{REF} percent", 1)
    assert check(f"1{REF}^2{REF}", 1, 2)
    assert check(f"1\n{REF}", 1)
    assert check(f"1{REF}[q:invented9]", 1)
    assert check("Sessions: [q:123456]")
    assert check("1[metric:ctr_7d]", metrics={"ctr_7d"})
    assert not check("7[metric:ctr_7d]", metrics={"ctr_7d"})


def test_exemptions_validate_complete_dates_times_and_task_literals():
    assert not check(
        "On 29 February 2024 (2024-02-29T09:30:00Z), at 9:30 AM, use 6 and 40%.",
        task="Compare 6 sections and the 40% drop.",
    )
    assert check("2026-02-29 at 25:30.")
    assert check("2026-11-01%")
    assert check("2026-11-01 %")
    assert check("9:30 AM%")
    assert check("Use 6", task="Compare 16 sections.")
    assert check("Use 6", task="Compare at 06:30.")
    assert check("Use 6", task="Compare item6.")
    assert check("Use 6%", task="Compare 6 sections.")
    assert check("Use 6\u200b%", task="Compare 6 sections.")
    assert check("Use 6[q:unknown]", task="Compare 6 sections.")
    assert check("Use 6[q:]", task="Compare 6 sections.")
    assert check("Use -6", task="Compare 6 sections.")


def _fold_model(brain, state, reply):
    [call] = brain.decide(state)
    return brain.fold(
        state,
        [call],
        [EffectResult(effect_id=call.effect_id, value=reply.model_dump(mode="json"))],
    )


def _sql_round(brain, state, *, kind="sql", value=None, error=None):
    state = _fold_model(brain, state, response(calls=[("same", kind, {})]))
    [call] = brain.decide(state)
    return brain.fold(
        state,
        [call],
        [EffectResult(effect_id=call.effect_id, value=value, **(error or {}))],
    )


def test_citation_evidence_survives_transcript_compaction_but_not_a_new_run():
    brain = ToolLoopBrain("analyst", "Investigate.", [], citations=True)
    state = brain.start("Look at 7 sources.", Pins())
    state = _sql_round(brain, state, value=query(123).model_dump(mode="json"))
    fresh = brain.continue_thread(state, "A new question.", Pins())
    fresh = _fold_model(brain, fresh, final(f"123{REF} and 7"))
    assert fresh.answer is None
    assert "unknown_query" in text(fresh.messages[-1])
    assert "uncited" in text(fresh.messages[-1])

    # A summary may replace all of the original messages. The state still has
    # the original task and the evidence from this agent's settled SQL call.
    compacted = state.model_copy(update={"messages": fresh.messages[-1:]})
    compacted = brain.State.model_validate_json(compacted.model_dump_json())
    compacted = _fold_model(brain, compacted, final(f"123{REF} and 7"))
    assert brain.decide(compacted)[0].answer == f"123{REF} and 7"
    [source] = compacted.strict_citations.sources
    assert (source.ref, source.tables, source.at) == (
        "q:abc123",
        ["traffic"],
        "2026-12-18T09:30:00Z",
    )


@pytest.mark.parametrize(
    ("kind", "value", "error"),
    [
        ("unrelated", query(123).model_dump(mode="json"), None),
        ("sql", {"query_id": "abc123", "rows": [[123]]}, None),
        ("sql", query(123).model_dump_json().replace("[[123]]", "[[1e999]]"), None),
        (
            "sql",
            query(123).model_dump(mode="json"),
            {"error_kind": "permanent", "error": "refused"},
        ),
    ],
)
def test_only_successful_sql_results_can_supply_query_evidence(kind, value, error):
    brain = ToolLoopBrain("analyst", "Investigate.", [], citations=True)
    state = _sql_round(
        brain, brain.start("Investigate.", Pins()), kind=kind, value=value, error=error
    )
    state = _fold_model(brain, state, final(f"123{REF}"))
    assert "unknown_query" in text(state.messages[-1])


def test_metric_definitions_are_taken_from_the_settled_tool_result():
    metric = MetricDefinition(
        metric_id="metric:rolling",
        name="rolling",
        label="Rolling traffic",
        description="Count over 28 days.",
        type="simple",
        measures=["traffic"],
        expression="SUM(clicks)",
        table="traffic",
        source="traffic.yml",
    )
    brain = ToolLoopBrain("analyst", "Investigate.", [], citations=True)
    state = _sql_round(
        brain,
        brain.start("Investigate.", Pins()),
        kind="search_metrics",
        value=[metric.model_dump(mode="json")],
    )
    accepted = _fold_model(brain, state, final("Count over 28[metric:rolling] days."))
    assert accepted.answer == "Count over 28[metric:rolling] days."
    rejected = _fold_model(brain, state, final("Count over 29[metric:rolling] days."))
    assert "no_match" in text(rejected.messages[-1])


async def test_markdown_strict_uses_same_turn_results_and_replays(tmp_path):
    data_dir = tiny_news(tmp_path / "data")
    engine = CountingEngine(DuckDBEngine(data_dir))
    sql = "SELECT sum(sessions) FROM traffic"
    expected = engine.query(sql, max_rows=1, timeout_s=10)
    engine.queries.clear()
    total = expected.rows[0][0]
    assert isinstance(total, int)
    answer = f"One result showed {total:,} [q:{expected.query_id}] sessions."
    path = tmp_path / "analyst.md"
    path.write_text(analyst_file(data_dir, citations=True))
    model = ScriptedModel(
        {
            ("llm:0",): response(
                text="Draft: 344 sessions.",
                calls=[
                    ("same-turn-sql", "sql", {"query": sql}),
                    ("same-turn-answer", "final_answer", {"answer": answer}),
                ],
            ),
        }
    )
    harness = Harness(
        [path],
        model=model,
        extensions={"analyst": [DataExtension(engine)]},
        home=tmp_path / "home",
    )
    done = await harness.run("analyst", "Investigate.")
    assert isinstance(done, Finished)
    assert (done.result.status, done.result.answer) == ("done", answer)
    events = harness.outbox.read()
    assert all(event["type"] != "TEXT_MESSAGE_CONTENT" for event in events)
    assert events[-1]["result"]["answer"] == answer
    replay = await harness.replay(done.run_id)
    assert replay.result.answer == answer
    assert replay.first_divergence is None and replay.live_calls == 0
    assert engine.queries == [sql]


async def test_grader_uses_current_agent_tools_and_cannot_hide_in_exemptions():
    grader = CitationGrader()
    forged = effect("agent:0.0/tool:0.0", "tool:sql", {}, query(123).model_dump())
    sql = effect("tool:0.0", "tool:sql", {}, json.dumps(query(10).model_dump()))
    record = run_record(
        input="Investigate 6 sources.",
        answer=f"On 2026-12-18, 6 sources had 10{REF} and 123{REF}.",
        effects=[forged, sql],
        outcome=[],
    )
    score = await grader.score(record, None)
    assert score.value == 0.5 and not score.passed
    assert "123" in score.reason


async def test_grader_distinguishes_a_number_free_answer_from_no_answer():
    grader = CitationGrader()
    no_answer = run_record(
        input="Investigate.", answer=None, status="failed", effects=[], outcome=[]
    )
    answer = run_record(
        input="Investigate.", answer="No decline.", effects=[], outcome=[]
    )
    missing = await grader.score(no_answer, None)
    present = await grader.score(answer, None)
    assert (missing.value, missing.passed) == (0, False)
    assert (present.value, present.passed) == (1, True)
