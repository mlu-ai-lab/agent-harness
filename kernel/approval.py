"""The kernel's half of C2: bind a request to its arguments and review an answer.

Pure, so the loop can issue and check approvals without a clock or I/O (ADR 0011);
`contract/approvals.py` exports both functions as the public API.

A question (F9, ADR 0110) is the other kind of request in a pause: it is bound to
its content (`question_hash`) as an approval is to its arguments, and its answer,
a `Choice`, is reviewed by `choice_problem`. `request_id` and `request_hash` read
either kind, so hosts and stores treat both the same way.
"""

import json
from hashlib import sha256
from typing import Literal

from pydantic import JsonValue

from kernel.effects import ApprovalRequest, Choice, Decision, Question, ToolFailure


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


def question_hash(question: Question) -> str:
    """sha256 hex of a question's content, as `args_hash` encodes arguments: its
    text, options, recommendation, qualities and scores. The id, scope and expiry
    are left out, so the same question asked again, or replayed, hashes the same."""
    content = question.model_dump(
        mode="json", exclude={"question_id", "scope", "expires_at"}
    )
    return args_hash("question", content)


def request_id(request: ApprovalRequest | Question) -> str:
    """The id answers are keyed by: the approval id or the question id."""
    if isinstance(request, Question):
        return request.question_id
    return request.approval_id


def request_hash(request: ApprovalRequest | Question) -> str:
    """What an answer is bound to: the arguments' hash, or the question's."""
    if isinstance(request, Question):
        return question_hash(request)
    return request.args_hash


def choice_problem(question: Question, choice: Choice) -> str | None:
    """Why `choice` doesn't answer `question`, or None when it does.

    An answer is one option of the question, with an optional note, or free
    text; anything else is asked again, as an invalid `Decision` is.
    """
    if choice.option_id is not None and choice.text is not None:
        return "give an option id or free text, not both"
    if choice.option_id is not None:
        if choice.option_id not in {option.id for option in question.options}:
            return f"{choice.option_id!r} is not an option of the question"
        return None
    if choice.text is None or not choice.text.strip():
        return "give an option id or non-empty free text"
    return None


def approval_of(request: ApprovalRequest | Question) -> ApprovalRequest | None:
    """`request` as an approval; None for a question (F9), which has no tool call."""
    if isinstance(request, Question):
        return None
    return request
