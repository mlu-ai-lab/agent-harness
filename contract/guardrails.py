"""The guardrails' pure ports (F6, ADR 0075): redaction and the injection check.

Both run in the redact-result stage on tool results; the redactor also runs on
trace content before export (P4).
"""

from typing import Protocol


class Redactor(Protocol):
    def redact(self, text: str) -> str:
        """Pure: secrets and personal data replaced with placeholders."""
        raise NotImplementedError


class InjectionCheck(Protocol):
    def check(self, text: str) -> str | None:
        """Pure: a reason when `text` looks like a prompt injection, else None."""
        raise NotImplementedError
