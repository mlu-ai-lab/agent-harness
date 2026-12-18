"""#132: `just run --json` shows a paused question with what answering it needs."""

from typing import Any, cast

from agents.cli import result, why
from kernel.effects import ApprovalRequest, Option, Question
from kernel.ids import RunScope
from kernel.ports import Paused

SCOPE = RunScope(thread_id="t", run_id="r", path=("tool:0.0",))
QUESTION = Question(
    question_id="tool:0.0/ask:0",
    scope=SCOPE,
    text="Which store?",
    options=[
        Option(id="a", label="A", gets="fast", gives_up="small"),
        Option(id="b", label="B", gets="big", gives_up="slow"),
    ],
    recommended="a",
    expires_at=10.0,
)
APPROVAL = ApprovalRequest(
    approval_id="tool:0.1/ask:0",
    scope=SCOPE,
    target_call_id="c1",
    tool="publish",
    args={"text": "plan"},
    args_hash="h",
)


def test_a_paused_question_shows_its_id_text_and_options():
    paused = Paused(run_id="r", segment=0, requests=[QUESTION, APPROVAL])
    shown = cast(dict[str, Any], result(paused, "t"))
    question, approval = shown["requests"]
    assert question["question_id"] == "tool:0.0/ask:0"
    assert question["text"] == "Which store?" and question["recommended"] == "a"
    assert [o["id"] for o in question["options"]] == ["a", "b"]
    assert "scope" not in question  # as for approvals: what to answer, not where
    assert approval == {
        "approval_id": "tool:0.1/ask:0",
        "tool": "publish",
        "args": {"text": "plan"},
        "args_hash": "h",
    }
    assert why(paused, "t") == (
        "paused: 1 question(s) and 1 approval(s) pending (thread t, run r)"
    )
    only = Paused(run_id="r", segment=0, requests=[APPROVAL])
    assert why(only, "t") == "paused: 1 approval(s) pending (thread t, run r)"
