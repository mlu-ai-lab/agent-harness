"""Strict citations (F10, #224, ADR 0115): every number checked before the answer.

In the answer each number carries a marker right after it: `[q:<query_id>]` for
a value from a `sql` result, or `[metric:<name>]` for a definition
`search_metrics` returned. `check_citations` is pure: it finds every number
(integers, decimals, thousands separators, percentages, currency, signs) and
reports one with no citation ("uncited"), one citing a query this run didn't
run ("unknown_query"), and one its query's result doesn't hold at the precision
shown ("no_match"). Dates, times and numbers copied from the task are exempt.
`position` is the number's character offset in the answer.

The tool-loop brain runs it on `final_answer` (`ToolLoopBrain(citations=True)`,
agent-file key `citations: strict`) and sends the problems back as A3 does;
after `citation_retries` failed tries the run ends `failed`, error "citations
failed". `CitationGrader` scores a run record with the same checker.
"""

from collections.abc import Collection, Mapping
from typing import Literal

from pydantic import BaseModel, JsonValue

from contract.data import QueryResult
from contract.evals import Score
from contract.records import RunRecord


class CitationProblem(BaseModel):
    number: str  # as written in the answer
    position: int  # its character offset in the answer
    reason: Literal["uncited", "unknown_query", "no_match"]
    ref: str | None = None  # the citation it carried, if any


def check_citations(
    answer: str,
    queries: Mapping[str, QueryResult],  # query_id -> the run's own sql result
    *,
    task: str,
    metrics: Collection[str] = (),  # metric names search_metrics returned
) -> list[CitationProblem]:
    raise NotImplementedError("#224: check_citations (F10)")


class CitationGrader:
    """An E5 `Scorer`: 1.0 when every number in the record's answer is cited and
    matches its query, else the share of good numbers, with the problems as its
    reason. The queries are the record's `sql` effects' results."""

    name = "citations"
    version = "1"

    def __init__(self):
        raise NotImplementedError("#224: CitationGrader (F10)")

    async def score(self, record: RunRecord, expected: JsonValue) -> Score:
        raise NotImplementedError("#224: CitationGrader.score (F10)")
