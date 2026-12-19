"""Read-only notifications from durable effect steps."""

from typing import Protocol

from pydantic import BaseModel, Field

from kernel.effects import Effect, EffectResult, Usage
from kernel.ids import RunScope


class EffectContext(BaseModel):
    thread_id: str
    run_id: str
    path: tuple[str, ...]
    attempt: int
    approval_call_hash: str | None = Field(default=None, exclude=True)

    @classmethod
    def at(cls, scope: RunScope, attempt: int) -> EffectContext:
        return cls(**dict(scope), attempt=attempt)


class Observer(Protocol):
    """The host supplies safe, isolated notifications at the effect boundary."""

    def effect_started(self, ctx: EffectContext, effect: Effect) -> None:
        return None

    def effect_finished(
        self, ctx: EffectContext, effect: Effect, result: EffectResult, usage: Usage
    ) -> None:
        return None


class _NoObserver(Observer): ...


NO_OBSERVER: Observer = _NoObserver()
