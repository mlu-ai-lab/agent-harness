"""Grade the data agent's text answer against its frozen case."""

import re

from agents.evals import RubricJudge
from agents.evals.graders import (
    CostBudget,
    ExactMatch,
    ForbiddenTools,
    LedgerOutcome,
    NumericTolerance,
    RequiredTools,
    StepBudget,
)
from contract.evals import Score, Scorer
from contract.records import RunRecord
from features.citations import CitationGrader
from kernel.effects import JsonValue
from kernel.ports import ModelPort

MODEL = "openai:gpt-5.4-nano"

# The agent retains its text interface. Project the requested, labelled lines
# into the existing exact and numeric graders; the citation grader gets the
# original answer and checks its figures against the recorded SQL results.
_LABELS = re.compile(
    r"^Cause: (?P<cause>[a-z_]+)\n"
    r"Slice: (?P<slice>[a-z_/]+)\n"
    r"Start: (?P<start>[0-9]{4}-[0-9]{2}-[0-9]{2})\n"
    r"Drop: (?P<drop>[0-9]+(?:\.[0-9]+)?)%\s*\[q:[a-z0-9]+\]$",
    re.MULTILINE,
)


def _labels(record: RunRecord) -> dict[str, JsonValue]:
    match = _LABELS.search(record.answer) if isinstance(record.answer, str) else None
    if match is None:
        return {}
    return {
        "cause": match["cause"],
        "slice": match["slice"],
        "start": match["start"],
        "drop": float(match["drop"]) / 100,
    }


class CauseLabels(ExactMatch):
    async def score(self, record: RunRecord, expected: JsonValue) -> Score:
        labels = _labels(record)
        labels.pop("drop", None)
        return await super().score(
            record.model_copy(update={"answer": labels}), expected
        )


class DropSize(NumericTolerance):
    async def score(self, record: RunRecord, expected: JsonValue) -> Score:
        return await super().score(
            record.model_copy(update={"answer": _labels(record)}), expected
        )


CODE_SCORERS = (
    CauseLabels(),
    DropSize(),
    RequiredTools(),
    ForbiddenTools(),
    LedgerOutcome(),
    StepBudget(),
    CostBudget(),
    CitationGrader(),
)


def build_scorers(model: ModelPort) -> tuple[Scorer, ...]:
    return (
        *CODE_SCORERS,
        RubricJudge(
            model,
            "Pass only if the explanation supports the selected cause and slice with "
            "specific evidence, explains the comparison used to estimate the change, "
            "and separates observed patterns from unverified operational claims. "
            "For seasonal_dip, look for a comparable decline across dimensions "
            "and no evidence of a localized fault. Penalize plausible-sounding "
            "assertions unsupported by the recorded tool results.",
        ),
    )
