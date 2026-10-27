from typing import Protocol

from pydantic import JsonValue

from kernel.ids import RunScope


class OutboxStore(Protocol):
    def append(self, key: str, event: dict[str, JsonValue]) -> int:
        raise NotImplementedError

    def read(self, after: int = 0) -> list[dict[str, JsonValue]]:
        raise NotImplementedError


class Outbox:
    def __init__(self, store: OutboxStore):
        raise NotImplementedError

    def emit(self, scope: RunScope, key: str, event: dict[str, JsonValue]) -> None:
        raise NotImplementedError

    def read(self, after: int = 0) -> list[dict[str, JsonValue]]:
        raise NotImplementedError
