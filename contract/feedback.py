"""Feedback on runs (E4, #178, ADR 0082, ADR 0118): ratings and labels people give.

A feedback is a rating (a number; thumbs up and down are 1 and 0), labels and
an optional comment on one run, by one user of the tenant that owns the run's
thread. Each is kept as given, beside any earlier ones: nothing is replaced or
merged. Feedback only watches (invariant 18): no store a run reads holds it.
"""

from typing import Protocol

from pydantic import BaseModel


class Feedback(BaseModel):
    thread_id: str
    run_id: str
    tenant_id: str
    user_id: str  # the verified caller who gave it
    rating: float
    labels: list[str] = []
    comment: str | None = None
    at: float  # when it was given (seconds since the epoch)


class FeedbackStore(Protocol):
    def add(self, feedback: Feedback) -> None:
        raise NotImplementedError

    def run(self, thread_id: str, run_id: str, *, tenant_id: str) -> list[Feedback]:
        """The run's feedback from `tenant_id`, in the order it was given."""
        raise NotImplementedError
