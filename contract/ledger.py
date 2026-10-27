from typing import Literal, Protocol

from pydantic import BaseModel

from kernel.effects import EffectResult
from kernel.pipeline import Stage
from kernel.ports import ToolPort


class LedgerEntry(BaseModel):
    status: Literal["started", "done"]
    result: EffectResult | None = None


class LedgerStore(Protocol):
    def get(self, key: str) -> LedgerEntry | None:
        raise NotImplementedError

    def start(self, key: str) -> None:
        raise NotImplementedError

    def finish(self, key: str, result: EffectResult) -> None:
        raise NotImplementedError

    def clear(self, key: str) -> None:
        raise NotImplementedError


class LedgerExtension:
    stage = Stage.LEDGER
    provides = frozenset({"ledger"})

    def __init__(self, store: LedgerStore):
        raise NotImplementedError

    def wrap_tools(self, tools: ToolPort) -> ToolPort:
        raise NotImplementedError
