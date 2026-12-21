"""Deployment destination policy shared by transports and composition."""

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from threading import Lock
from typing import Literal
from urllib.parse import urlsplit

from contract.audit import AuditEvent, AuditSink

DestinationKind = Literal["model", "trace", "storage", "outbound"]
_HOST = re.compile(r"[a-zA-Z0-9.-]+|\[[a-fA-F0-9:]+\]")


def origin(value: str) -> str:
    """An exact network origin, with no URL credentials, query, or resource path."""
    try:
        url = urlsplit(value)
        port = url.port
    except ValueError:
        raise ValueError("Expected a destination origin") from None
    host = url.hostname
    if (
        url.scheme not in {"https", "http", "postgresql"}
        or not host
        or not _HOST.fullmatch(f"[{host}]" if ":" in host else host)
        or url.username is not None
        or url.path not in {"", "/"}
        or "?" in value
        or "#" in value
        or any(c.isspace() or ord(c) < 32 for c in value)
    ):
        raise ValueError("Expected a destination origin")
    authority = f"[{host}]" if ":" in host else host
    expected = authority if port is None else f"{authority}:{port}"
    if url.netloc.lower() != expected:
        raise ValueError("Expected a destination origin")
    return f"{url.scheme}://{expected}"


class DestinationRefused(ValueError):
    """An outbound destination was refused before contact."""


@dataclass(frozen=True)
class DestinationUse:
    kind: DestinationKind
    endpoint: str


class DestinationPolicy:
    def __init__(
        self,
        allowlist: Mapping[DestinationKind, Sequence[str]],
        audit: AuditSink,
        *,
        fixed: Sequence[DestinationUse] = (),
    ):
        self._approved = {
            kind: tuple(dict.fromkeys(origin(endpoint) for endpoint in endpoints))
            for kind, endpoints in allowlist.items()
        }
        self.audit = audit
        self._fixed = tuple(fixed)
        self._change = Lock()
        for use in self._fixed:
            self.require(use)

    def allowlist(self) -> dict[DestinationKind, tuple[str, ...]]:
        return self._approved.copy()

    def replace_allowlist(
        self, allowlist: Mapping[DestinationKind, Sequence[str]]
    ) -> None:
        """Apply a validated policy to this composition and its bound adapters."""
        with self._change:
            candidate = DestinationPolicy(allowlist, self.audit, fixed=self._fixed)
            if candidate._approved != self._approved:
                self.audit.emit(AuditEvent("settings_changed"))
                self._approved = candidate._approved

    def require(self, use: DestinationUse) -> None:
        """Check the transport's destination before transmitting any data."""
        try:
            endpoint = origin(use.endpoint)
        except ValueError:
            self.audit.emit(AuditEvent("destination_refused"))
            raise DestinationRefused(
                f"Refused {use.kind} destination with an invalid origin"
            ) from None
        if endpoint not in self._approved.get(use.kind, ()):
            self.audit.emit(AuditEvent("destination_refused", destination=endpoint))
            raise DestinationRefused(
                f"Refused {use.kind} destination {endpoint}: absent from the allowlist"
            )

    def touch_source(self, source: str, use: DestinationUse) -> None:
        """For a data-source adapter, check and audit before making its call."""
        self.require(use)
        self.audit.emit(AuditEvent("source_touched", source=source))
