"""The audit trail (S3, S4, ADR 0083): who did what, for which tenant, and how it ended.

Every server request writes one line (route, thread and run, outcome), and the
credentials broker writes one per secret lookup, never the value. Lines are
never rewritten; retention (S9) keeps them past a run's window. A line names the
caller, never a credential.
"""

from dataclasses import dataclass
from typing import Literal, Protocol

from pydantic import BaseModel, JsonValue


class AuditLine(BaseModel):
    at: float
    who: str | None  # the verified user, or the credentials handle's ref
    tenant_id: str | None
    action: str  # "POST /threads/{thread_id}/runs" (the route's template), "secret"
    thread_id: str | None = None
    run_id: str | None = None
    outcome: str  # the HTTP status code ("200", "404"), or "found" / "missing"
    detail: dict[str, JsonValue] = {}  # e.g. {"name": <secret name>}; never a value


class AuditLog(Protocol):
    def write(self, line: AuditLine) -> None:
        raise NotImplementedError

    def lines(self, *, tenant_id: str | None = None) -> list[AuditLine]:
        """Every line in writing order; only `tenant_id`'s when given."""
        raise NotImplementedError


AuditKind = Literal[
    "run_started",
    "tool_touched",
    "source_touched",
    "destination_refused",
    "detector_warning",
    "erasure_requested",
    "erasure_completed",
    "erasure_rechecked",
    "erasure_alert",
    "settings_changed",
]


@dataclass(frozen=True)
class AuditEvent:
    """R1 audit payload. Person references must already be stand-in codes.

    Tool and source names are deployment metadata. Never copy input, results,
    identity claims or exception text into an audit event.
    """

    kind: AuditKind
    reader_code: str | None = None
    destination: str | None = None
    tool: str | None = None
    source: str | None = None
    run_id: str | None = None

    event_id: str | None = None
    occurred_at: float | None = None
    receipt_id: str | None = None


class AuditSink(Protocol):
    def emit(self, event: AuditEvent) -> None:
        """Deduplicate redelivered events by event_id when one is present."""
        ...
