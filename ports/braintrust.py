"""The Braintrust export (E1, #225, ADR 0112): the one module that imports braintrust,
an optional extra.

`BraintrustExporter(project, *, sample)` is a `RecordSink`: each record it keeps,
with its scores when an eval run has them, becomes one experiment row (input,
output, expected, scores, and metadata with the version stamps and the run's
Langfuse trace URL). `sample` keeps us inside the free tier: an int N sends 1 in
N records (1: every one), a string sends only the records of the run so named
(the nightly eval). `BRAINTRUST_API_KEY` comes from Doppler. Watch only: a failing
endpoint is logged and never raises (invariant 18).
"""

from collections.abc import Sequence

from contract.evals import Score
from contract.records import RecordSink, RunRecord


class BraintrustExporter(RecordSink):
    def __init__(self, project: str, *, sample: int | str = 1):
        raise NotImplementedError("#225: BraintrustExporter (E1)")

    def export(self, record: RunRecord, scores: Sequence[Score] = ()) -> None:
        raise NotImplementedError("#225: BraintrustExporter.export (E1)")
