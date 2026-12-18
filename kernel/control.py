"""Run control at durable boundaries. Messages stay opaque to the kernel."""

import math
from collections.abc import Awaitable, Callable
from typing import Literal

from pydantic import BaseModel, Field, JsonValue

from kernel.effects import ModelFailure

CANCELLED = "cancelled"
TIMEOUT = "timeout"
type StopReason = Literal["cancelled", "timeout"]
type InputKind = Literal["steer", "follow_up"]


class Boundary(BaseModel):
    messages: list[JsonValue] = Field(default_factory=list)
    stop: StopReason | None = None


class ModelStopped(ModelFailure):
    def __init__(self, reason: StopReason):
        super().__init__("permanent", reason)
        self.reason = reason


type ReadStop = Callable[[], StopReason | None]
type WaitStop = Callable[[], Awaitable[StopReason]]
type SaveStop = Callable[[StopReason], StopReason]


def timeout(value: object) -> float | None:
    if value is None:
        return None
    if not isinstance(value, bool) and isinstance(value, (int, float)):
        try:
            if value > 0 and math.isfinite(value):
                return float(value)
        except OverflowError:
            pass
    raise ValueError("timeout_s must be a finite number above 0")


def run_timeout(requested: float | None, configured: float | None) -> float | None:
    return min(
        (value for value in (timeout(requested), configured) if value is not None),
        default=None,
    )
