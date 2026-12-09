from collections.abc import Sequence
from typing import Protocol

from kernel.brain import Pins
from kernel.ids import RunScope


class PinStore(Protocol):
    def get(self, scope: RunScope) -> Pins | None:
        raise NotImplementedError

    def put(self, scope: RunScope, pins: Pins) -> None:
        raise NotImplementedError


class SkillCatalogue(Protocol):
    def snapshot(self, names: Sequence[str]) -> Pins:
        raise NotImplementedError

    def attach(self, store: PinStore) -> None:
        """Pinned reads (read_skill) resolve a run's pin through this store."""
        raise NotImplementedError


class Pinner:
    """The runtime's pin step (C3): one pin per run scope, taken once, then reused."""

    def __init__(self, library: SkillCatalogue, store: PinStore):
        self.library, self.store = library, store
        library.attach(store)

    def pin(self, scope: RunScope, skills: Sequence[str]) -> Pins:
        pinned = self.store.get(scope)
        if pinned is not None:
            return pinned
        pins = self.library.snapshot(skills)
        self.store.put(scope, pins)
        return self.store.get(scope) or pins  # a racing writer's pin wins
