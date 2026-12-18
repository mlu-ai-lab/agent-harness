"""Score a cited investigation with the same graders as the live suite."""

from pathlib import Path

import pytest

from contract.evals import Case
from contract.records import RunRecord
from features.skills import yaml_mapping

CASES = Path(__file__).resolve().parents[2] / "evals/data_agent/cases"
QID = "abcdef123456"


def load_case() -> Case:
    path = CASES / "source-off-01.yml"
    return Case.model_validate(yaml_mapping(path.read_text(), document=str(path)))


@pytest.mark.parametrize(
    ("replace", "score_name"),
    [
        (None, None),
        (("source_off", "seasonal_dip"), "exact_match"),
        (("source/newsletter", "source/direct"), "exact_match"),
        (("2026-11-01", "2026-11-02"), "exact_match"),
        (("75%", "10%"), "numeric_tolerance"),
        ((f" [q:{QID}]", ""), "citations"),
    ],
)
async def test_planted_outcome_graders(replace, score_name):
    from evals.data_agent.scorers import CODE_SCORERS

    case = load_case()
    answer = (
        f"Cause: source_off\nSlice: source/newsletter\nStart: 2026-11-01\n"
        f"Drop: 75% [q:{QID}]\n\nNewsletter sessions declined across devices."
    )
    if replace:
        answer = answer.replace(*replace)
    record = RunRecord(
        schema_version=1,
        thread_id="t",
        run_id="r",
        trace_id=None,
        user_id=None,
        tenant_id=None,
        input=case.task,
        answer=answer,
        citations=[],
        effects=[
            {
                "path": "tool:0.0",
                "kind": "tool:sql",
                "arguments": {},
                "result": {
                    "query_id": QID,
                    "tables": ["traffic"],
                    "at": "2026-12-18T00:00:00Z",
                    "columns": ["drop"],
                    "rows": [[0.75]],
                    "row_count": 1,
                    "truncated": False,
                },
                "attempts": 1,
                "cost_usd": None,
            },
            {
                "path": "tool:0.1",
                "kind": "tool:search_metrics",
                "arguments": {},
                "result": [],
                "attempts": 1,
                "cost_usd": None,
            },
        ],
        outcome=[],
        stamps=[],
        usage={"cost_usd": "0.03"},
        status="done",
    )
    failed = {
        score.grader
        for grader in CODE_SCORERS
        if not (score := await grader.score(record, case.expected)).passed
    }
    if score_name:
        assert score_name in failed
    else:
        assert not failed


async def test_one_frozen_case_runs_through_pydantic_evals(tmp_path):
    from pydantic_ai.models.function import FunctionModel

    from agents.evals import run_trials
    from agents.harness import Harness
    from evals.data_agent.scorers import CODE_SCORERS
    from ports.model import PydanticAIModel
    from scripts.news_data import generate
    from tests.blocks import reference_agent
    from tests.data_agent import Investigator

    case = load_case()
    seed, cause = case.environment.seed, case.environment.cause
    assert seed is not None and isinstance(cause, str)
    truth = generate(seed, cause, tmp_path / "reference")

    class CitedInvestigator(Investigator):
        def lead(self, turn, delegates, sql):
            if turn == 1:
                return [
                    (
                        "sql",
                        {
                            "query": f'SELECT 1 - "after" / "before" AS drop FROM ({truth["sql"]})'
                        },
                    )
                ]
            if turn == 2:
                result = sql[0]
                fraction = result["rows"][0][0]
                return [
                    (
                        "final_answer",
                        {
                            "answer": (
                                "Cause: source_off\nSlice: source/newsletter\n"
                                f"Start: {truth['start']}\n"
                                f"Drop: {fraction:.1%} [q:{result['query_id']}]\n\n"
                                "Newsletter traffic is the likely contributor."
                            )
                        },
                    )
                ]
            return super().lead(turn, delegates, sql)

    agent = reference_agent("data_agent")
    harness = Harness.from_dir(
        agent / "agents",
        model=PydanticAIModel(
            FunctionModel(
                CitedInvestigator(truth, "subscribers"), model_name="claude-sonnet-4-5"
            )
        ),
        home=tmp_path / "runs",
    )
    try:
        report = await run_trials(harness, [case], CODE_SCORERS, agent="data_agent")
    finally:
        harness.close()

    [result] = report.cases
    assert result.error is None
    [trial] = result.trials
    assert trial.passed, trial.scores
    assert report.pass_at_k == report.pass_hat_k == 1
    assert report.cost_usd is not None and report.cost_usd > 0
