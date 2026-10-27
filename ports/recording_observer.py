from collections.abc import Mapping

from kernel.effects import ApprovalRequest, Decision, Effect, EffectResult
from kernel.observer import EffectContext, Observer, RunInfo
from kernel.ports import RunStatus


class RecordingObserver(Observer):
    records: list[dict]

    def __init__(self):
        raise NotImplementedError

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
