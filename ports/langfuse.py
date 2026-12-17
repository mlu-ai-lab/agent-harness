"""Feedback scores in Langfuse (E4, #178, ADR 0082): the one module that imports langfuse.

A rating reaches the run's trace as a score named "rating", and each label as a
score named after it with value 1. The `langfuse` SDK is an optional extra; the
server calls `send_score` only when tracing is on, and a failed send is logged
by the caller and never fails its request.
"""


def send_score(
    *, trace_id: str, name: str, value: float, comment: str | None = None
) -> None:
    """One score on the trace `trace_id` (32 hex digits, the run's OpenTelemetry trace)."""
    raise NotImplementedError("#178: send_score (E4)")
