from collections.abc import Mapping
from typing import Protocol

from pydantic import BaseModel

from kernel.effects import ApprovalRequest, Decision, Effect, EffectResult
from kernel.ports import RunStatus


class EffectContext(BaseModel):
    thread_id: str
    run_id: str
    path: tuple[str, ...]
    attempt: int


class RunInfo(BaseModel):
    thread_id: str
    run_id: str
    agent: str


class Observer(Protocol):
    def run_started(self, run: RunInfo) -> None:
        raise NotImplementedError

    def effect_started(self, ctx: EffectContext, effect: Effect) -> None:
        raise NotImplementedError

    def effect_finished(
        self,
        ctx: EffectContext,
        effect: Effect,
        result: EffectResult,
        usage: Mapping[str, int],
    ) -> None:
        raise NotImplementedError

    def run_finished(self, run: RunInfo, outcome: RunStatus) -> None:
        raise NotImplementedError

    def human_requested(self, ctx: EffectContext, request: ApprovalRequest) -> None:
        raise NotImplementedError

    def human_resolved(
        self, ctx: EffectContext, request: ApprovalRequest, decision: Decision
    ) -> None:
        raise NotImplementedError
