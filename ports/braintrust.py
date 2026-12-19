"""Sample public run records into Braintrust experiments (E1, ADR 0112)."""

import logging
import os
from collections.abc import Sequence
from functools import cache
from hashlib import sha256
from importlib.util import find_spec
from threading import Lock
from typing import TYPE_CHECKING
from urllib.parse import quote

from contract.evals import Score
from contract.extras import MissingExtra, extra_imports
from contract.records import RecordSink, RunRecord

if TYPE_CHECKING:
    from braintrust.logger import BraintrustState, Experiment

_log = logging.getLogger(__name__)
_lock = Lock()


class _SDKDiagnostics:
    """Bridge the pinned SDK's background flush diagnostics to application logs."""

    def write(self, message: str) -> int:
        if "log request failed" in message or "Dropping batch" in message:
            # SDK diagnostics can include an upstream response body.
            _log.warning("Braintrust failed to flush run records")
        return len(message)


@cache
def _state() -> BraintrustState:
    from braintrust.logger import BraintrustState, _HTTPBackgroundLogger

    state = BraintrustState()
    logger = state.global_bg_logger()
    if isinstance(logger, _HTTPBackgroundLogger):
        logger.outfile = _SDKDiagnostics()
    return state


def _trace_url(trace_id: str | None) -> str | None:
    if trace_id is None:
        return None
    base = (
        os.getenv("LANGFUSE_BASE_URL")
        or os.getenv("LANGFUSE_HOST")
        or "https://cloud.langfuse.com"
    )
    project = quote(os.getenv("LANGFUSE_PROJECT_ID") or "harness-dev", safe="")
    return f"{base.rstrip('/')}/project/{project}/traces/{quote(trace_id, safe='')}"


class BraintrustExporter(RecordSink):
    def __init__(self, project: str, *, sample: int | str = 1):
        if find_spec("braintrust") is None:
            raise MissingExtra("braintrust")
        if isinstance(sample, int) and sample < 1:
            raise ValueError("Braintrust sample must be at least one")
        if isinstance(sample, str) and not sample.strip():
            raise ValueError("Braintrust experiment name must not be empty")
        self.project = project
        self.sample = sample
        self._experiment: Experiment | None = None

    def export(self, record: RunRecord, scores: Sequence[Score] = ()) -> None:
        if isinstance(self.sample, int):
            digest = sha256(record.run_id.encode()).digest()
            if int.from_bytes(digest) % self.sample:
                return
        try:
            with _lock:
                experiment = self._open_experiment()
                experiment.start_span(
                    set_current=False,
                    id=record.run_id,
                    input=record.input,
                    output=record.answer,
                    scores={score.grader: score.value for score in scores},
                    metadata={
                        "run_id": record.run_id,
                        "thread_id": record.thread_id,
                        "stamps": [
                            stamp.model_dump(mode="json") for stamp in record.stamps
                        ],
                        "trace_url": _trace_url(record.trace_id),
                    },
                ).end()
                experiment.flush()
        except Exception as error:
            _log.warning("Braintrust export failed (%s)", type(error).__name__)

    def _open_experiment(self) -> Experiment:
        with extra_imports("braintrust"):
            import braintrust

        if self._experiment is None:
            api_key = os.getenv("BRAINTRUST_API_KEY")
            if not api_key:
                raise ValueError("BRAINTRUST_API_KEY is required")
            self._experiment = braintrust.init(
                project=self.project,
                experiment=self.sample if isinstance(self.sample, str) else None,
                update=isinstance(self.sample, str),
                api_key=api_key,
                set_current=False,
                state=_state(),
            )
        return self._experiment
