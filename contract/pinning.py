from collections.abc import Sequence
from typing import Protocol

from kernel.brain import Pins
from kernel.ids import RunScope


class PinStore(Protocol):
    def get(self, scope: RunScope) -> Pins | None:
        raise NotImplementedError

    def put(self, scope: RunScope, pins: Pins) -> None:
        raise NotImplementedError


class Pinner:
    def __init__(self, library, store: PinStore):
        raise NotImplementedError

    def pin(self, scope: RunScope, skills: Sequence[str]) -> Pins:
        raise NotImplementedError
