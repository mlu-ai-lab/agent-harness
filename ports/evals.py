"""The trial runner's engine (E3, #227, ADR 0112): Pydantic Evals, the one module
that imports pydantic_evals.

`run_dataset` turns our cases into a Pydantic Evals `Dataset` named `name`, runs
`task` once per case and trial (`repeat=trials`), and runs each of our scorers as
one of its evaluators. A scorer's `Score` reports as the score `<scorer name>`
(its value and reason) and the assertion `<scorer name>.passed`, so the report
holds both (ADR 0117). It returns Pydantic Evals' `EvaluationReport` as it is.
"""

from collections.abc import Awaitable, Callable, Sequence

from contract.evals import Case, Score, Scorer, safe_score
from contract.extras import extra_imports
from contract.records import RunRecord

with extra_imports("evals"):
    from pydantic_evals import Case as DatasetCase
    from pydantic_evals import Dataset
    from pydantic_evals.evaluators import (
        EvaluationReason,
        EvaluatorContext,
        EvaluatorOutput,
        FunctionEvaluator,
    )
    from pydantic_evals.reporting import EvaluationReport
    from scipy.stats import t


async def run_dataset(
    name: str,
    cases: Sequence[Case],
    task: Callable[[Case], Awaitable[RunRecord]],
    scorers: Sequence[Scorer],
    *,
    trials: int = 1,
) -> EvaluationReport[Case, RunRecord, None]:
    report, _ = await evaluate_trials(name, cases, task, scorers, trials=trials)
    return report


async def evaluate_trials(
    name: str,
    cases: Sequence[Case],
    task: Callable[[Case], Awaitable[RunRecord]],
    scorers: Sequence[Scorer],
    *,
    trials: int,
) -> tuple[EvaluationReport[Case, RunRecord, None], dict[tuple[str, str], Score]]:
    scores: dict[tuple[str, str], Score] = {}
    dataset = Dataset[Case, RunRecord, None](
        name=name,
        cases=[DatasetCase(name=case.case_id, inputs=case) for case in cases],
        evaluators=[_evaluator(scorer, scores) for scorer in scorers],
    )
    # A model port or fake can have its own rate or ordering constraints.
    report = await dataset.evaluate(
        task, name=name, repeat=trials, max_concurrency=1, progress=False
    )
    return report, scores


def _evaluator(
    scorer: Scorer, scores: dict[tuple[str, str], Score]
) -> FunctionEvaluator[Case, RunRecord, None]:
    async def evaluate(ctx: EvaluatorContext[Case, RunRecord, None]) -> EvaluatorOutput:
        score = await safe_score(scorer, ctx.output, ctx.inputs.expected)
        scores[ctx.output.run_id, scorer.name] = score
        return {
            scorer.name: EvaluationReason(score.value, score.reason),
            f"{scorer.name}.passed": EvaluationReason(score.passed, score.reason),
        }

    return FunctionEvaluator(
        evaluate, evaluation_name=scorer.name, version=scorer.version
    )


def student_t_critical(degrees_of_freedom: int) -> float:
    return float(t.ppf(0.975, df=degrees_of_freedom))
