"""E5 edge cases outside the U81 acceptance matrix."""

import pytest
from opentelemetry import trace
from pydantic import ValidationError

from agents.evals import RubricJudge
from agents.evals.graders import ExactMatch, LedgerOutcome, NumericTolerance, safe_score
from contract.evals import Score
from ports.otel import HarnessSpanProcessor
from tests.m3 import run_record
from tests.support import ScriptedModel, response, span_capture


async def test_safe_score_isolates_a_scorer_that_mutates_before_raising():
    class BrokenScorer:
        name = "broken"
        version = "1"

        async def score(self, record, expected):
            record.effects.clear()
            expected["answer"].clear()
            raise ValueError("broken grader")

    record = run_record()
    expected = {"answer": {"drop": 0.75}}
    score = await safe_score(BrokenScorer(), record, expected)
    assert not score.passed and "broken grader" in score.reason
    assert record == run_record()
    assert expected == {"answer": {"drop": 0.75}}


async def test_json_booleans_do_not_match_numbers():
    record = run_record(answer={"count": True})
    exact = await ExactMatch().score(record, {"answer": {"count": 1}})
    numeric = await NumericTolerance().score(record, {"numbers": {"count": 1}})
    assert not exact.passed and not numeric.passed


async def test_numeric_tolerance_includes_the_relative_boundary():
    score = await NumericTolerance(rel=0.05).score(
        run_record(answer={"drop": -0.95, "baseline": 0}),
        {"numbers": {"drop": -1, "baseline": 0}},
    )
    assert score.passed


async def test_ledger_grader_counts_repeated_commits():
    record = run_record()
    [effect] = record.outcome
    record.outcome.append(effect.model_copy(update={"idempotency_key": "second"}))
    grader = LedgerOutcome()
    assert not (await grader.score(record, {"side_effects": ["publish"]})).passed
    assert (await grader.score(record, {"side_effects": ["publish", "publish"]})).passed


@pytest.mark.parametrize("value", [-0.01, 1.01, float("nan")])
def test_score_rejects_values_outside_the_unit_interval(value):
    with pytest.raises(ValidationError):
        Score(
            value=value, passed=True, reason="test", grader="grader", grader_version="1"
        )


async def test_judge_credits_and_traces_the_model_that_supplied_the_valid_verdict(
    tmp_path, monkeypatch
):
    capture = span_capture()
    capture.provider.add_span_processor(HarnessSpanProcessor())
    monkeypatch.setattr(trace, "get_tracer_provider", lambda: capture.provider)
    tracer = capture.provider.get_tracer("test")

    def verdict(value, name):
        result = response(
            calls=[
                ("c0", "final_answer", {"value": value, "passed": True, "reason": "ok"})
            ]
        )

        def complete(_request):
            with tracer.start_as_current_span(name):
                return result.model_copy(update={"model": name})

        return complete

    model = ScriptedModel(
        {("llm:0",): verdict(2, "first"), ("llm:1",): verdict(0.9, "fallback")}
    )
    judge = RubricJudge(model, "Check the conclusion.", home=tmp_path)
    score = await judge.score(run_record(), {})
    assert score.value == 0.9 and score.judge_model == "fallback"

    first, fallback, judge_span = capture.spans()
    assert judge_span["name"] == "invoke_agent rubric"
    assert all(span["parent_id"] == judge_span["span_id"] for span in (first, fallback))
    assert first["trace_id"] == fallback["trace_id"] == judge_span["trace_id"]
