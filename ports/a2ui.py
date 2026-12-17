"""Questions and approvals as A2UI messages (F9, ADR 0076): the one module that
imports `a2ui` (G2). The stub imports nothing from the library yet: #132 does.
"""

from pydantic import JsonValue

from kernel.effects import ApprovalRequest, Question


def to_a2ui(request: ApprovalRequest | Question) -> list[dict[str, JsonValue]]:
    """The A2UI messages that show `request` as a card: options, the recommended
    one and the scores for a question; the tool and arguments for an approval."""
    raise NotImplementedError("#132: to_a2ui (F9)")
