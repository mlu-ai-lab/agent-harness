"""Read-only audit events for the runtime's run-start notifications."""

from contract.audit import AuditEvent, AuditSink
from contract.observer import Observer, RunInfo
from kernel.effects import ApprovalRequest, Choice, Decision, Question
from kernel.observer import EffectContext
from kernel.ports import RunStatus


class AuditObserver(Observer):
    def __init__(self, sink: AuditSink):
        self.sink = sink

    def run_started(self, run: RunInfo) -> None:
        self.sink.emit(AuditEvent("run_started", run_id=run.run_id))

    def run_finished(self, run: RunInfo, outcome: RunStatus) -> None:
        pass

    def human_requested(
        self, ctx: EffectContext, request: ApprovalRequest | Question
    ) -> None:
        pass

    def human_resolved(
        self,
        ctx: EffectContext,
        request: ApprovalRequest | Question,
        decision: Decision | Choice,
    ) -> None:
        pass
