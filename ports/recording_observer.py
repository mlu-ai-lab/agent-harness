"""An observer that keeps every callback as JSON, for tests (P4, M0)."""

from pydantic import BaseModel

from contract.observer import Observer, RunInfo
from kernel.effects import (
    ApprovalRequest,
    Choice,
    Decision,
    Effect,
    EffectResult,
    Question,
    Usage,
)
from kernel.observer import EffectContext
from kernel.ports import RunStatus


class RecordingObserver(Observer):
    """`records` holds one dict per callback, in call order.

    Each has `kind` (the callback's name) and its arguments by parameter name,
    dumped as JSON: `run`, `outcome`, `ctx`, `effect`, `result`, `usage`,
    `request`, `decision`.
    """

    records: list[dict]

    def __init__(self):
        self.records = []

    def _record(self, kind: str, **args: object) -> None:
        self.records.append(
            {"kind": kind} | {name: _json(value) for name, value in args.items()}
        )

    def run_started(self, run: RunInfo) -> None:
        self._record("run_started", run=run)

    def effect_started(self, ctx: EffectContext, effect: Effect) -> None:
        self._record("effect_started", ctx=ctx, effect=effect)

    def effect_finished(
        self,
        ctx: EffectContext,
        effect: Effect,
        result: EffectResult,
        usage: Usage,
    ) -> None:
        self._record(
            "effect_finished", ctx=ctx, effect=effect, result=result, usage=usage
        )

    def run_finished(self, run: RunInfo, outcome: RunStatus) -> None:
        self._record("run_finished", run=run, outcome=outcome)

    def human_requested(
        self, ctx: EffectContext, request: ApprovalRequest | Question
    ) -> None:
        self._record("human_requested", ctx=ctx, request=request)

    def human_resolved(
        self,
        ctx: EffectContext,
        request: ApprovalRequest | Question,
        decision: Decision | Choice,
    ) -> None:
        self._record("human_resolved", ctx=ctx, request=request, decision=decision)


def _json(value: object) -> object:
    return value.model_dump(mode="json") if isinstance(value, BaseModel) else value
