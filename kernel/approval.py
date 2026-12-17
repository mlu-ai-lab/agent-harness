"""The kernel's half of C2: bind a request to its arguments and review an answer.

Pure, so the loop can issue and check approvals without a clock or I/O (ADR 0011);
`contract/approvals.py` exports both functions as the public API.
"""

import json
from hashlib import sha256
from typing import Literal

from pydantic import JsonValue

from kernel.effects import ApprovalRequest, Decision, Question, ToolFailure


def args_hash(tool: str, args: dict[str, JsonValue]) -> str:
    """sha256 hex of canonical UTF-8 JSON `[tool, args]`: sorted keys, `(",", ":")`.

    Every recorded decision depends on this encoding: never change it. Arguments
    with no JSON encoding (NaN, infinity, non-JSON values, lone surrogates) are
    `invalid_args`, so no human is asked to approve them (invariant 8).
    """
    try:
        encoded = json.dumps(
            [tool, args],
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        ).encode()
    except (TypeError, ValueError, RecursionError) as exc:
        raise ToolFailure(
            "invalid_args", f"Arguments are not canonical JSON: {exc}"
        ) from None
    return sha256(encoded).hexdigest()


type ReviewOutcome = Literal["approved", "denied", "stale"]


def review(request: ApprovalRequest, decision: Decision) -> ReviewOutcome:
    """A decision only counts for the exact arguments it was shown (invariant 7)."""
    if decision.args_hash != request.args_hash:
        return "stale"
    return "approved" if decision.approved else "denied"


def approval_of(request: ApprovalRequest | Question) -> ApprovalRequest:
    """`request` as an approval: a question in a pause comes with F9 (#132)."""
    if isinstance(request, Question):
        raise NotImplementedError("#132: a Question in a pause (F9)")
    return request
