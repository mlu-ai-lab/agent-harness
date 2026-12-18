"""Feedback on runs over HTTP (E4, #178, ADR 0082, ADR 0141).

A POST on a run stores one feedback, then, when the app has `scores` (tracing
is on: `ports.langfuse.send_score` in production), sends it to the run's trace
as scores: "rating" with the rating and the comment, and one score per label
with value 1. The trace is the one saved with the run when it started (ADR
0061), so the scores land on the trace its spans are on.

The stored row is the record. The scores go out after the response, each on
its own: one that fails is logged and retried by nobody, and never fails the
request or the other scores. Nothing here writes to a store a run reads, so
feedback never changes a run (invariant 18).
"""

import asyncio
import logging
import time
from collections.abc import Callable
from typing import Annotated, Literal

from pydantic import BaseModel, Field, JsonValue, StringConstraints

from agents.harness import Harness
from contract.feedback import Feedback

logger = logging.getLogger(__name__)

THUMBS = {"up": 1.0, "down": 0.0}

type Label = Annotated[str, StringConstraints(min_length=1)]


class GiveFeedback(BaseModel):
    """A POST's body: a finite number, or a thumb ("up" is 1, "down" 0)."""

    rating: Literal["up", "down"] | Annotated[float, Field(allow_inf_nan=False)]
    labels: list[Label] = []
    comment: str | None = None

    def given(self, thread_id: str, run_id: str, *, user_id: str, tenant_id: str):
        """The feedback to store; a label given twice is kept once."""
        rating = self.rating
        return Feedback(
            thread_id=thread_id,
            run_id=run_id,
            tenant_id=tenant_id,
            user_id=user_id,
            rating=THUMBS[rating] if isinstance(rating, str) else rating,
            labels=list(dict.fromkeys(self.labels)),
            comment=self.comment,
            at=time.time(),
        )


def shown(feedback: Feedback) -> dict[str, JsonValue]:
    """As GET lists it: {rating, labels, comment, user_id, at}."""
    return feedback.model_dump(
        mode="json", include={"rating", "labels", "comment", "user_id", "at"}
    )


async def send_scores(
    scores: Callable[..., None], harness: Harness, feedback: Feedback
) -> None:
    """Each score to the run's trace; never raises (invariant 18)."""
    try:
        trace_id = await asyncio.to_thread(
            harness.trace_id, feedback.thread_id, feedback.run_id
        )
    except Exception:
        logger.warning(
            "feedback on run %s: no trace read", feedback.run_id, exc_info=True
        )
        return
    if trace_id is None:
        logger.warning(
            "feedback on run %s: the run has no saved trace", feedback.run_id
        )
        return
    sent: list[tuple[str, float, str | None]] = [
        ("rating", feedback.rating, feedback.comment),
        *((label, 1, None) for label in feedback.labels),
    ]
    for name, value, comment in sent:
        try:
            await asyncio.to_thread(
                scores, trace_id=trace_id, name=name, value=value, comment=comment
            )
        except Exception:
            logger.warning(
                "feedback score %r on trace %s not sent", name, trace_id, exc_info=True
            )
