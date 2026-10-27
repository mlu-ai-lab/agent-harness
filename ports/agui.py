from pydantic import JsonValue

from contract.outbox import Outbox
from kernel.effects import ApprovalRequest, Decision
from kernel.ids import RunScope
from kernel.ports import EventSink


class AgUiSink(EventSink):
    def __init__(self, outbox: Outbox):
        raise NotImplementedError

    def emit(self, scope: RunScope, key: str, event: dict[str, JsonValue]) -> None:
        raise NotImplementedError


def to_interrupt(request: ApprovalRequest) -> dict[str, JsonValue]:
    raise NotImplementedError


def decision_from_resume(entry: dict[str, JsonValue]) -> Decision:
    raise NotImplementedError
