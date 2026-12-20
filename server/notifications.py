"""F2.5 notification interfaces (#441, ADR 0235)."""

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from fastapi import FastAPI


@dataclass(frozen=True)
class Notification:
    id: str
    run_id: str
    kind: str
    device_token: str


class NotificationSender(Protocol):
    def send(self, notification: Notification) -> None:
        """Deliver a notification through the configured sender."""


class NotificationDelivery:
    def __init__(
        self,
        database: str | Path,
        *,
        sender: NotificationSender,
        enabled: Mapping[str, bool],
    ) -> None:
        raise NotImplementedError("#441 Notification delivery")

    def deliver_pending(self) -> None:
        """Send enabled pending notifications from the durable run events."""
        raise NotImplementedError("#441 Notification delivery")


def install_notification_routes(
    app: FastAPI, *, delivery: NotificationDelivery
) -> None:
    """Install the authenticated device registration route."""
    raise NotImplementedError("#441 Notification registration")
