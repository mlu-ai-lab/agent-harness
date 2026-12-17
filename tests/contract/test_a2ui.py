"""UI1 (building blocks, #132): `ports/a2ui.py` builds A2UI messages that
`a2ui-agent-sdk`'s schema accepts and that equal pinned JSON files (F9, ADR 0076).

The owning ticket records the pins in tests/contract/a2ui/ and Mi approves them.
"""

import json
from pathlib import Path

import pytest
from pydantic import TypeAdapter

from kernel.effects import ApprovalRequest, Option, Question
from kernel.ids import RunScope
from tests.support import stub_xfail

PINS = Path(__file__).with_name("a2ui")
SCOPE = RunScope(thread_id="t1", run_id="r1", path=("tool:0.2", "ask:0"))
DECISION = Question(
    question_id="q-storage",
    scope=SCOPE,
    text="Where should the run files live?",
    options=[
        Option(
            id="sqlite", label="SQLite", gets="no setup", gives_up="one machine only"
        ),
        Option(
            id="postgres",
            label="Postgres",
            gets="every worker sees them",
            gives_up="a database to run",
            current=True,
        ),
        Option(
            id="s3",
            label="S3",
            gets="cheap and large",
            gives_up="a network call per read",
        ),
    ],
    recommended="postgres",
    qualities=["reach", "cost"],
    scores={
        "sqlite": {"reach": "low", "cost": "high"},
        "postgres": {"reach": "high", "cost": "medium"},
        "s3": {"reach": "high", "cost": "high"},
    },
    expires_at=1_800_000_000.0,
)
FREE_TEXT = Question(
    question_id="q-name", scope=SCOPE, text="What should the report be called?"
)
APPROVAL = ApprovalRequest(
    approval_id="tool:0.1/ask:0",
    scope=RunScope(thread_id="t1", run_id="r1", path=("tool:0.1", "ask:0")),
    target_call_id="call_1",
    tool="publish",
    args={"text": "Signups fell 12%"},
    args_hash="3f2a",
    reason="publish needs approval",
    expires_at=1_800_000_000.0,
)


def schema():
    from a2ui.core.schema import AgentToRendererMessage

    return TypeAdapter(AgentToRendererMessage)


@stub_xfail("#132")
@pytest.mark.parametrize(
    ("name", "request_"),
    [
        pytest.param("decision_question", DECISION, id="decision_question"),
        pytest.param("free_text_question", FREE_TEXT, id="free_text_question"),
        pytest.param("approval", APPROVAL, id="approval"),
    ],
)
def test_UI1_a2ui_messages_validate_and_equal_their_pins(name, request_):
    from ports.a2ui import to_a2ui

    messages = to_a2ui(request_)
    assert messages, "a request becomes at least one A2UI message"
    adapter = schema()
    for message in messages:
        adapter.validate_python(message)  # raises when the SDK's schema refuses it
    assert to_a2ui(request_) == messages  # the same request, the same messages
    text = json.dumps(messages)
    if isinstance(request_, Question):
        assert request_.text in text
        for option in request_.options:
            assert (
                option.label in text and option.gets in text and option.gives_up in text
            )
    else:
        assert request_.tool in text and request_.args["text"] in text
    path = PINS / f"{name}.json"
    assert path.exists(), f"{path.name} is missing: #132 records it and Mi approves it"
    assert json.loads(path.read_text()) == messages
