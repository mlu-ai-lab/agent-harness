"""Ask the user (F9, ADR 0076): the `ask_user` tool the tool-loop brain answers
itself, the question rules, and a plain text renderer.

Questions and approvals share one pause and one store; a `Choice` reaches the model
as the `ask_user` result, advice and never control.
"""

from kernel.effects import ApprovalRequest, Question, ToolSpec


def ask_user_spec() -> ToolSpec:
    """The `ask_user` tool the model sees: a free-text or a decision question."""
    raise NotImplementedError("#132: ask_user_spec (F9)")


def validate_question(question: Question) -> list[str]:
    """Each broken rule, naming its field; empty for a valid question."""
    raise NotImplementedError("#132: validate_question (F9)")


def render_text(request: ApprovalRequest | Question) -> str:
    """A pause's request as plain text: options, gains, costs, the recommended and
    current marks, and the score table in quality order."""
    raise NotImplementedError("#132: render_text (F9)")
