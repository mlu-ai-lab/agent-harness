from unittest.mock import AsyncMock

from agents.harness import Harness
from kernel.effects import (
    AgentResult,
    ApprovalRequest,
    Choice,
    Decision,
    Option,
    Question,
)
from kernel.ids import RunScope
from kernel.ports import Finished, Paused
from tests.live.test_reference_agents import finished


async def test_finished_answers_approvals_and_both_kinds_of_question():
    scope = RunScope(thread_id="thread", run_id="run", path=())
    pause = Paused(
        run_id="run",
        segment=0,
        requests=[
            ApprovalRequest(
                approval_id="approval",
                scope=scope,
                target_call_id="call",
                tool="publish",
                args={},
                args_hash="hash",
            ),
            Question(
                question_id="decision",
                scope=scope,
                text="Which approach?",
                options=[
                    Option(
                        id="inline",
                        label="Inline",
                        gets="fewer files",
                        gives_up="reuse",
                    ),
                    Option(
                        id="helper", label="Helper", gets="reuse", gives_up="brevity"
                    ),
                ],
                recommended="helper",
            ),
            Question(question_id="free-text", scope=scope, text="Any constraints?"),
        ],
    )
    result = AgentResult(status="done", answer="done", steps=2)
    harness = AsyncMock(spec=Harness)
    harness.resume.return_value = Finished(run_id="run", result=result)

    assert await finished(harness, pause) == result

    harness.resume.assert_awaited_once()
    resumed, answers = harness.resume.await_args.args
    assert resumed == pause
    assert set(answers) == {"approval", "decision", "free-text"}
    assert answers["approval"] == Decision(
        approved=True, args_hash="hash", approver="live"
    )
    assert answers["decision"] == Choice(option_id="helper", answerer="live")
    free_text = answers["free-text"]
    assert isinstance(free_text, Choice)
    assert free_text.option_id is None and free_text.text and free_text.text.strip()
