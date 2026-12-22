"""Structured R1 audit entries written to one project's Cloud Logging log."""

from collections.abc import Callable
from dataclasses import asdict
from datetime import UTC, datetime

from contract.audit import AuditEvent
from contract.extras import extra_imports

LOG_NAME = "harness-real-data-audit"
LOGGING_ORIGIN = "https://logging.googleapis.com"


class CloudLoggingAudit:
    def __init__(self, write: Callable[[dict], None]):
        self.write = write

    @classmethod
    def for_project(cls, project: str) -> CloudLoggingAudit:
        with extra_imports("gcp"):
            from google.cloud.logging_v2 import Client

        logger = Client(project=project).logger(LOG_NAME)

        def write(payload: dict) -> None:
            if payload.get("event_id") is None:
                logger.log_struct(payload)
            else:
                logger.log_struct(
                    payload,
                    insert_id=payload["event_id"],
                    timestamp=datetime.fromtimestamp(payload["occurred_at"], UTC),
                )

        return cls(write)

    def emit(self, event: AuditEvent) -> None:
        payload = asdict(event)
        if event.event_id is None:
            for key in ("event_id", "occurred_at", "receipt_id"):
                del payload[key]
        self.write(payload)
