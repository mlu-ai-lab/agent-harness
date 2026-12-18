"""The trial runner's engine (E3, #227, ADR 0112): Pydantic Evals, the one module
that imports pydantic_evals.

`run_dataset` turns our cases into a Pydantic Evals `Dataset` named `name`, runs
`task` once per case and trial (`repeat=trials`), and runs each of our scorers as
one of its evaluators. A scorer's `Score` reports as the score `<scorer name>`
(its value and reason) and the assertion `<scorer name>.passed`, so the report
holds both (ADR 0117). It returns Pydantic Evals' `EvaluationReport` as it is.
"""

from collections.abc import Awaitable, Callable, Sequence
from typing import Any

from contract.evals import Case, Scorer
from contract.records import RunRecord


async def run_dataset(
    name: str,
    cases: Sequence[Case],
    task: Callable[[Case], Awaitable[RunRecord]],
    scorers: Sequence[Scorer],
    *,
    trials: int = 1,
) -> Any:  # pydantic_evals.reporting.EvaluationReport
    raise NotImplementedError("#227: run_dataset (E3)")
