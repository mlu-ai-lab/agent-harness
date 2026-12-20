"""UI2: frontend declarations, result messages and segment completion on the wire."""

import json

import pytest
from ag_ui.core import RunAgentInput, RunFinishedEvent

from contract.outbox import Outbox
from ports.agui import (
    AgUiSink,
    FrontendToolsPendingImplementation,
    frontend_tool_offers,
    frontend_tool_results,
)
from runtimes.wiring import Backend
from tests.f1 import ACT_SCHEMA, offer
from tests.support import EVENT, run_scope

pytestmark = pytest.mark.xfail(
    strict=True, raises=FrontendToolsPendingImplementation, reason="#412"
)


def test_UI2_frontend_offers_and_results_are_standard_agui():
    tool = offer("act", ACT_SCHEMA)
    [declared] = frontend_tool_offers([tool])
    message = {
        "id": "app-result",
        "role": "tool",
        "toolCallId": "run/tool:0.0/model-call",
        "content": '{"selected":"report"}',
        "error": "selection was stale",
    }
    [result] = frontend_tool_results([message])
    wire = RunAgentInput.model_validate(
        {
            "threadId": "thread",
            "runId": "run",
            "tools": [tool],
            "messages": [message],
        }
    )
    assert wire.tools == [declared]
    assert wire.messages == [result]
    assert result.tool_call_id == message["toolCallId"]
    assert result.error == message["error"]
    assert json.loads(result.content) == {"selected": "report"}


def test_UI2_pending_completion_has_valid_and_stable_wire_call_ids(tmp_stores):
    scope = run_scope("tool:0.0")
    start = {"type": "RUN_STARTED", "segment": 0}
    call = {
        "path": list(scope.path),
        "call_id": "model-call",
        "name": "act",
        "args": {"target": "report"},
    }
    finish = {"type": "RUN_FINISHED", "segment": 0, "pending_client_calls": [call]}
    facts = [
        start,
        *(
            call | {"type": kind}
            for kind in (
                "TOOL_CALL_START",
                "TOOL_CALL_ARGS",
                "TOOL_CALL_END",
            )
        ),
        finish,
    ]
    outbox = Outbox(Backend(tmp_stores.database).outbox)
    for _ in range(2):
        sink = AgUiSink(outbox)
        for index, fact in enumerate(facts):
            sink.emit(scope, f"frontend-{index}", fact)
    events = [row["event"] for row in outbox.read(0)]
    assert [e["type"] for e in events] == [fact["type"] for fact in facts]
    for event in events:
        EVENT.validate_python(event)
    ids = [event["toolCallId"] for event in events[1:4]]
    assert ids == ["r/tool:0.0/model-call"] * 3
    assert json.loads(events[2]["delta"]) == {"target": "report"}
    finished = RunFinishedEvent.model_validate(events[-1])
    assert finished.run_id == "r.0"
    assert finished.outcome.pending_tool_call_ids == [ids[0]]
