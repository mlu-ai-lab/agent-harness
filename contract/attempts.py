from typing import Protocol

from kernel.ids import RunScope


class AttemptStore(Protocol):
    def increment(self, scope: RunScope) -> int:
        raise NotImplementedError
