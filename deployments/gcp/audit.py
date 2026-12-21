"""Structured R1 audit entries written to one project's Cloud Logging log."""

from collections.abc import Callable
from dataclasses import asdict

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
        return cls(logger.log_struct)

    def emit(self, event: AuditEvent) -> None:
        self.write(asdict(event))
