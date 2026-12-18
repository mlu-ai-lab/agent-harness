"""The trial runner and the rubric judge (E3 #227, E5 #226, ADR 0112).

`run_trials` runs each case `trials` times through `ports.evals.run_dataset`
(Pydantic Evals): our cases are its dataset, each trial a task call, our
scorers its evaluators. Each trial runs on a fresh thread with freshly
generated data (an `Environment`'s generator, seed and cause, checked against
its checksum) or a recorded run's tool results (E2), so two trials share no
thread, ledger row, memory or file. Every `write` and `irreversible` tool is
swapped for its fake in `fakes` through the tool port; a tool with no fake fails
the case before any trial runs, unless the case is tagged
`model-played:<tool>` (ADR 0117). `split` "dev" never loads a case tagged
`held-out`.

A trial passes when every scorer's `Score` passed. The report gives pass@k and
pass^k per case and overall (k = trials), cost and steps, and Pydantic Evals'
own report; `paired_difference` compares two reports of the same cases.
`RubricJudge` is a scorer and comparer that runs as an agent through a Harness
of its own on our model port, so its calls are effects of its own run.
"""

from collections.abc import Callable, Mapping, Sequence
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, JsonValue

from agents.harness import Harness
from contract.evals import Case, Preference, Score, Scorer
from contract.records import RecordSink, RunRecord
from kernel.ports import ModelPort


class TrialResult(BaseModel):
    record: RunRecord
    scores: list[Score]
    passed: bool  # every score passed


class CaseResult(BaseModel):
    case_id: str
    trials: list[TrialResult] = []
    error: str | None = None  # why the case failed before any trial ran
    pass_at_k: float
    pass_hat_k: float


class TrialReport(BaseModel):
    k: int  # trials per case
    cases: list[CaseResult]
    pass_at_k: float  # the mean over cases
    pass_hat_k: float
    cost_usd: Decimal | None  # every trial's runs; None when one had no price
    steps: int  # model calls over every trial
    report: Any = None  # Pydantic Evals' EvaluationReport


class Paired(BaseModel):
    """b minus a over the cases both reports hold: each case's mean score value
    over its trials and scorers; a 95% interval from Student's t (n - 1)."""

    n: int
    mean_difference: float
    low: float
    high: float


async def run_trials(
    harness: Harness,
    cases: Sequence[Case],
    scorers: Sequence[Scorer],
    *,
    agent: str,
    trials: int = 1,
    split: Literal["dev", "held-out", "all"] = "dev",
    sinks: Sequence[RecordSink] = (),
    fakes: Mapping[str, Callable[..., JsonValue]] = {},
) -> TrialReport:
    raise NotImplementedError("#227: run_trials (E3)")


def paired_difference(a: TrialReport, b: TrialReport) -> Paired:
    raise NotImplementedError("#227: paired_difference (E3)")


class RubricJudge:
    """A `Scorer` and `Comparer`: a judge agent asked to grade a record against
    `rubric`. Its answer is `{value, passed, reason}` for `score` and `{winner,
    reason}` for `compare`; its `Score` names the model that answered
    (`ModelResult.model`) as `judge_model` and the rubric's sha256 (a prefix of
    at least 12 hex digits) as `grader_version`. `home` holds the judge's own
    stores; None, a temporary folder."""

    name = "rubric"
    version: str  # the rubric's sha256 prefix

    def __init__(self, model: ModelPort, rubric: str, *, home: Path | None = None):
        raise NotImplementedError("#226: RubricJudge (E5)")

    async def score(self, record: RunRecord, expected: JsonValue) -> Score:
        raise NotImplementedError("#226: RubricJudge.score (E5)")

    async def compare(self, a: RunRecord, b: RunRecord) -> Preference:
        raise NotImplementedError("#226: RubricJudge.compare (E5)")
