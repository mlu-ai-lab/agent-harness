"""U79 (M3, #224): strict citations, every number checked before the answer (F10).

`cited_answers` holds two fixed `sql` results and answers over them. The brain
tests run `ToolLoopBrain(citations=True)` with a `@tool` named `sql` that serves
those results, so they need no DuckDB (#219): the checker reads the results of
tools named `sql` in the transcript (ADR 0117). As with A3's `answer_retries`,
`citation_retries=2` sends problems back twice; a third bad answer fails the run.
"""

import json
from decimal import Decimal

import pytest

from agents.harness import Harness
from agents.toolloop import ToolLoopBrain
from agents.tools import tool
from features.citations import CitationGrader, check_citations
from kernel.ports import Finished
from tests.blocks import requests_at
from tests.m3 import AT, Q_SOURCES, Q_TOTAL, CitedAnswers, effect, run_record
from tests.support import ScriptedModel, final, response, stub_xfail, text


def problems(answer, cited, **options):
    found = check_citations(answer, cited.queries, task=cited.task, **options)
    return [(p.number, p.reason, p.ref) for p in found]


def test_U79_a_fully_cited_answer_has_no_problems(cited_answers):
    assert problems(cited_answers.good, cited_answers) == []
    assert problems(cited_answers.rounded_ok, cited_answers) == []


def test_U79_dates_times_and_task_numbers_are_exempt(cited_answers):
    assert problems(cited_answers.exempt, cited_answers) == []


def test_U79_each_bad_number_is_named_with_its_position_and_reason(cited_answers):
    c = cited_answers
    [uncited] = check_citations(c.uncited, c.queries, task=c.task)
    assert (uncited.number, uncited.reason, uncited.ref) == ("3,210", "uncited", None)
    assert uncited.position == c.uncited.index("3,210")
    assert problems(c.unknown, c) == [("3,210", "unknown_query", "q:ffffffffffff")]
    assert problems(c.miscopied, c) == [("3,201", "no_match", f"q:{Q_SOURCES}")]
    assert problems(c.rounded_bad, c) == [("74.9%", "no_match", f"q:{Q_SOURCES}")]
    assert problems(c.arithmetic, c) == [("25%", "no_match", f"q:{Q_SOURCES}")]


def test_U79_a_metric_citation_names_a_definition_search_metrics_returned(
    cited_answers,
):
    c = cited_answers
    assert problems(c.metric, c, metrics={"ctr_7d"}) == []
    assert problems(c.metric, c) == [("7", "unknown_query", "metric:ctr_7d")]


def test_U79_the_checker_is_pure(cited_answers):
    c = cited_answers
    first = check_citations(c.uncited, c.queries, task=c.task)
    assert check_citations(c.uncited, c.queries, task=c.task) == first


# ---- in the tool-loop brain -----------------------------------------------------


def sql_tool(cited: CitedAnswers):
    results = cited.sql_results()

    @tool
    def sql(query: str) -> str:
        """Run one read-only SELECT over the news site's tables."""
        return json.dumps(results[Q_TOTAL if "total" in query else Q_SOURCES])

    return sql


def harness(tmp_path, cited, script, **options):
    sql = sql_tool(cited)
    brain = ToolLoopBrain("analyst", "Investigate.", [sql], citations=True, **options)
    model = ScriptedModel(script)
    return Harness([brain], model=model, tools=[sql], home=tmp_path / "home"), model


def queried(*answers):
    """llm:0 runs both queries; each later call gives the next answer."""
    steps = {
        ("llm:0",): response(
            calls=[
                ("call_a", "sql", {"query": "by source"}),
                ("call_b", "sql", {"query": "total"}),
            ]
        )
    }
    for n, answer in enumerate(answers, start=1):
        steps[(f"llm:{n}",)] = final(answer, call_id=f"call_{n}")
    return steps


async def test_U79_problems_go_back_to_the_model_and_a_corrected_answer_passes(
    tmp_path, cited_answers
):
    c = cited_answers
    h, model = harness(tmp_path, c, queried(c.uncited, c.good))
    done = await h.run("analyst", c.task, thread="t1")
    assert isinstance(done, Finished)
    assert (done.result.status, done.result.answer) == ("done", c.good)
    shown = text(requests_at(model, ("llm:2",))[0].messages[-1])
    assert "3,210" in shown and "uncited" in shown
    assert str(c.uncited.index("3,210")) in shown  # where it is


async def test_U79_after_two_retries_the_run_fails_naming_the_last_problems(
    tmp_path, cited_answers
):
    c = cited_answers
    h, model = harness(tmp_path, c, queried(c.uncited, c.unknown, c.miscopied))
    done = await h.run("analyst", c.task, thread="t1")
    assert isinstance(done, Finished)
    assert done.result.status == "failed"
    error = done.result.error or ""
    assert error.startswith("citations failed")
    assert "3,201" in error and "no_match" in error  # the last answer's problem
    assert len(model.requests) == 4  # the first answer and two retries


async def test_U79_citation_retries_is_configurable(tmp_path, cited_answers):
    c = cited_answers
    h, model = harness(tmp_path, c, queried(c.uncited), citation_retries=0)
    done = await h.run("analyst", c.task, thread="t1")
    assert isinstance(done, Finished) and done.result.status == "failed"
    assert len(model.requests) == 2


async def test_U79_a_replay_gives_the_same_verdicts_with_no_live_call(
    tmp_path, cited_answers
):
    c = cited_answers
    h, _model = harness(tmp_path, c, queried(c.miscopied, c.good))
    done = await h.run("analyst", c.task, thread="t1")
    assert isinstance(done, Finished) and done.result.answer == c.good
    report = await h.replay(done.run_id)
    assert report.first_divergence is None and report.live_calls == 0
    assert report.result.answer == c.good


@stub_xfail("#225: Harness.record")
async def test_U79_the_run_record_lists_each_cited_query(tmp_path, cited_answers):
    c = cited_answers
    h, _model = harness(tmp_path, c, queried(c.good))
    done = await h.run("analyst", c.task, thread="t1")
    record = h.record(done.run_id)
    cited = {x.ref: (x.tables, x.at) for x in record.citations}
    assert cited == {
        f"q:{Q_SOURCES}": (["traffic"], AT),
        f"q:{Q_TOTAL}": (["traffic"], AT),
    }


# ---- the grader -----------------------------------------------------------------


def cited_record(cited: CitedAnswers, answer: str):
    effects = [
        effect("llm:0", "llm"),
        *[
            effect(f"tool:0.{i}", "tool:sql", {"query": q}, result)
            for i, (q, result) in enumerate(cited.sql_results().items())
        ],
        effect("llm:1", "llm"),
    ]
    return run_record(input=cited.task, answer=answer, effects=effects, outcome=[])


async def test_U79_the_citation_grader_scores_the_share_of_good_numbers(cited_answers):
    c = cited_answers
    grader = CitationGrader()
    perfect = await grader.score(cited_record(c, c.good), None)
    assert (perfect.value, perfect.passed) == (1.0, True)
    assert perfect.grader == "citations" and perfect.grader_version
    # Two numbers: 12,840 is good, 3,210 is uncited.
    half = await grader.score(cited_record(c, c.uncited), None)
    assert half.value == pytest.approx(0.5) and not half.passed
    assert "3,210" in half.reason and "uncited" in half.reason
    assert Decimal(1) >= Decimal(str(half.value)) >= 0
