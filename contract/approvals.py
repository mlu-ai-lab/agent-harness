from typing import Protocol

from pydantic import JsonValue

from kernel.effects import ApprovalRequest, Decision, EffectResult
from kernel.ids import RunScope


def args_hash(tool: str, args: dict[str, JsonValue]) -> str:
    raise NotImplementedError


def review(request: ApprovalRequest, decision: Decision) -> EffectResult:
    raise NotImplementedError


class ApprovalStore(Protocol):
    def get(self, scope: RunScope) -> Decision | None:
        raise NotImplementedError

    def put(self, scope: RunScope, decision: Decision) -> None:
        raise NotImplementedError


class ApprovalsExtension:
    def __init__(self, store: ApprovalStore):
        raise NotImplementedError
