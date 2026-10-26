"""Approval review: a decision only authorises the exact arguments it was shown. Pure."""
from typing import Literal

from step8.core.types import ApprovalRequest, Decision


def review(request: ApprovalRequest, decision: Decision) -> Literal["approved", "denied", "stale"]:
    if decision.args_hash != request.args_hash:
        return "stale"            # approver saw different arguments: ask again, never execute
    return "approved" if decision.approved else "denied"
