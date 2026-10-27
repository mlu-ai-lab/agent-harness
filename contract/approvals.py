from typing import Literal, Protocol

from pydantic import JsonValue

from kernel.effects import ApprovalRequest, Decision
from kernel.ids import RunScope
from kernel.pipeline import Stage


def args_hash(tool: str, args: dict[str, JsonValue]) -> str:
    raise NotImplementedError


def review(
    request: ApprovalRequest, decision: Decision
) -> Literal["approved", "denied", "stale"]:
    raise NotImplementedError


class ApprovalStore(Protocol):
    def get(self, scope: RunScope) -> Decision | None:
        raise NotImplementedError

    def put(self, scope: RunScope, decision: Decision) -> None:
        raise NotImplementedError


class ApprovalsExtension:
    stage = Stage.APPROVAL
    provides = frozenset({"approvals"})

    def __init__(self, store: ApprovalStore):
        raise NotImplementedError
