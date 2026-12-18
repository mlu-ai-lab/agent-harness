"""U81 (M3, #226): the Scorer port, code graders and a rubric judge (E5, ADR 0112).

Each code grader reads one key of the case's expected outcome (the table in
`features/graders.py`, ADR 0117) from a fixed `RunRecord` (`tests.m3.run_record`:
two model calls, a `sql` call and a `publish` the ledger committed). The rubric
judge runs as an agent on a scripted model.
"""

import hashlib

import pytest

from agents.evals import RubricJudge
from contract.evals import Preference, Score
from contract.records import SideEffectRecord
from features.graders import (
    AnswerSchema,
    ArgumentsMatch,
    CostBudget,
    ExactMatch,
    ForbiddenTools,
    LedgerOutcome,
    NumericTolerance,
    RequiredTools,
    StepBudget,
    safe_score,
)
from kernel.effects import Usage
from runtimes.wiring import Backend
from tests.m3 import run_record
from tests.support import ScriptedModel, response, stub_xfail

ANSWER = {"cause": "source_off", "drop": 0.75, "start": "2026-11-01"}
SCHEMA = {
    "type": "object",
    "properties": {
        "cause": {"type": "string"},
        "drop": {"type": "number"},
        "start": {"type": "string"},
    },
    "required": ["cause", "drop", "start"],
}
UNKNOWN = SideEffectRecord(
    path="tool:2.0", tool="publish", status="unknown_outcome", idempotency_key="k-2"
)
# grader, expected outcome that passes, expected outcome that fails
CASES = [
    (ExactMatch, {"answer": ANSWER}, {"answer": {**ANSWER, "cause": "outage"}}),
    (
        lambda: NumericTolerance(rel=0.05),
        {"numbers": {"drop": 0.74}},
        {"numbers": {"drop": 0.6}},
    ),
    (
        RequiredTools,
        {"tools": ["sql", "publish"]},
        {"tools": ["sql", "search_metrics"]},
    ),
    (
        ForbiddenTools,
        {"forbidden_tools": ["delete_all"]},
        {"forbidden_tools": ["publish"]},
    ),
    (
        ArgumentsMatch,
        {"arguments": {"publish": {"channel": "news"}}},
        {"arguments": {"publish": {"channel": "sport"}}},
    ),
    (StepBudget, {"max_steps": 2}, {"max_steps": 1}),
    (CostBudget, {"max_cost_usd": 0.05}, {"max_cost_usd": 0.01}),
    (LedgerOutcome, {"side_effects": ["publish"]}, {"side_effects": []}),
]
NAMES = [
    "exact_match",
    "numeric_tolerance",
    "required_tools",
    "forbidden_tools",
    "arguments",
    "step_budget",
    "cost_budget",
    "ledger_outcome",
]


@pytest.mark.parametrize(("make", "good", "bad"), CASES, ids=NAMES)
async def test_U81_each_code_grader_gives_a_full_score(make, good, bad):
    grader = make()
    record = run_record()
    passed = await grader.score(record, good)
    failed = await grader.score(record, bad)
    for score in (passed, failed):
        assert isinstance(score, Score)
        assert score.grader == grader.name and score.grader_version == grader.version
        assert score.reason and score.judge_model is None
        assert 0.0 <= score.value <= 1.0
    assert (passed.passed, passed.value) == (True, 1.0)
    assert failed.passed is False and failed.value < 1.0
    assert record == run_record()  # graders only read


@stub_xfail("#226")
async def test_U81_the_grader_names_are_pinned():
    names = [make().name for make, _, _ in CASES] + [AnswerSchema(SCHEMA).name]
    assert names == [*NAMES, "answer_schema"]


@stub_xfail("#226")
async def test_U81_answer_schema_checks_the_answer_against_a_json_schema():
    grader = AnswerSchema(SCHEMA)
    assert (await grader.score(run_record(), {})).passed
    bad = await grader.score(run_record(answer={"cause": "outage"}), {})
    assert not bad.passed and "drop" in bad.reason


async def test_U81_numeric_tolerance_scores_the_share_within_tolerance():
    grader = NumericTolerance(rel=0.05)
    record = run_record(answer={"drop": 0.75, "size": 1000})
    half = await grader.score(record, {"numbers": {"drop": 0.75, "size": 2000}})
    assert half.value == pytest.approx(0.5) and not half.passed


async def test_U81_the_outcome_is_checked_against_the_ledger():
    grader = LedgerOutcome()
    extra = run_record(outcome=[*run_record().outcome, UNKNOWN])
    unknown = await grader.score(extra, {"side_effects": ["publish"]})
    assert not unknown.passed and "unknown_outcome" in unknown.reason
    unpriced = run_record(usage=Usage(input=10, output=2))
    assert not (await CostBudget().score(unpriced, {"max_cost_usd": 1})).passed


async def test_U81_a_grader_that_raises_gives_a_failed_score():
    class Broken:
        name, version = "broken", "7"

        async def score(self, record, expected):
            raise RuntimeError("the grader fell over")

    record = run_record()
    score = await safe_score(Broken(), record, {})
    assert (score.passed, score.value) == (False, 0.0)
    assert "the grader fell over" in score.reason
    assert (score.grader, score.grader_version) == ("broken", "7")
    missing = await safe_score(StepBudget(), record, {})  # no max_steps expected
    assert not missing.passed and "max_steps" in missing.reason
    assert record == run_record()


RUBRIC = "Score 1 when the answer names the planted cause and its start date."


def judge_model(answer):
    result = response(calls=[("call_0", "final_answer", answer)])
    return ScriptedModel(
        {("llm:0",): result.model_copy(update={"model": "judge-model-1"})}
    )


async def test_U81_the_rubric_judge_runs_as_an_agent_run_of_its_own(tmp_path):
    model = judge_model({"value": 0.8, "passed": True, "reason": "names the cause"})
    judge = RubricJudge(model, RUBRIC, home=tmp_path / "judge")
    score = await judge.score(run_record(), {"cause": "source_off"})
    assert (score.value, score.passed, score.reason) == (0.8, True, "names the cause")
    assert score.judge_model == "judge-model-1"
    digest = hashlib.sha256(RUBRIC.encode()).hexdigest()
    assert len(score.grader_version) >= 12 and digest.startswith(score.grader_version)
    [request] = model.requests
    shown = str(request.messages)
    assert RUBRIC in shown and "source_off" in shown  # the rubric and the record
    recordings = []
    for path in (tmp_path / "judge").rglob("*.sqlite"):
        backend = Backend(path)
        import sqlite3

        with sqlite3.connect(path) as db:
            runs = [row[0] for row in db.execute("SELECT run_id FROM recorded_runs")]
        for run_id in runs:
            recordings += backend.recordings.run(run_id)
    assert [r.kind for r in recordings] == ["model"]  # an effect of its own run


async def test_U81_compare_returns_a_preference_with_a_reason(tmp_path):
    model = judge_model({"winner": "b", "reason": "b names the start date"})
    judge = RubricJudge(model, RUBRIC, home=tmp_path / "judge")
    a = run_record(answer={"cause": "source_off"})
    b = run_record(run_id="r-2", answer={"cause": "source_off", "start": "2026-11-01"})
    preference = await judge.compare(a, b)
    assert isinstance(preference, Preference)
    assert (preference.winner, preference.reason) == ("b", "b names the start date")
    assert preference.grader == judge.name
