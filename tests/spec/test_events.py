import pytest

from contract.approvals import ApprovalsExtension, args_hash
from contract.sqlite import SQLiteApprovalStore
from kernel.effects import ApprovalRequest, Decision
from kernel.ids import RunScope
from ports.agui import decision_from_resume, to_interrupt
from ports.jsonschema import JsonSchemaValidator
from tests.harness import host
from tests.support import ScriptBrain, call, spec


@pytest.mark.xfail(strict=True, reason="#9", raises=NotImplementedError)
@pytest.mark.parametrize("cancelled", [False, True])
def test_U15_interrupt_resume_round_trip(cancelled):
    request = ApprovalRequest(
        approval_id="approval",
        scope=RunScope(thread_id="t", run_id="r", path=("agent:0.1", "tool:0.0")),
        target_call_id="call_0",
        tool="echo",
        args={},
        args_hash=args_hash("echo", {}),
        expires_at=9999999999,
    )
    event = to_interrupt(request)
    assert event["id"] == request.approval_id
    assert event["metadata"]["args_hash"] == request.args_hash
    assert event["toolCallId"].endswith("call_0")
    answer = decision_from_resume(
        {
            "interruptId": event["id"],
            "status": "cancelled" if cancelled else "resolved",
            "payload": {
                "approved": True,
                "args_hash": request.args_hash,
                "approver": "Mi",
                "message": "cancelled" if cancelled else "yes",
            },
        }
    )
    assert isinstance(answer, Decision)
    assert answer.approved == (not cancelled)
    assert answer.args_hash == request.args_hash


@pytest.mark.xfail(strict=True, reason="#9", raises=NotImplementedError)
async def test_U34_outbox_run_scopes_and_segments(tmp_path):
    from contract.outbox import Outbox
    from contract.sqlite import SQLiteOutboxStore
    from kernel.ports import Finished, Paused
    from ports.agui import AgUiSink

    outbox = Outbox(SQLiteOutboxStore(tmp_path / "harness.sqlite"))
    brain = ScriptBrain([[call()]], tools=[spec(requires_approval=True)])
    h = host(
        tmp_path,
        [brain],
        runtime="langgraph",
        sink=AgUiSink(outbox),
        extensions=[
            ApprovalsExtension(SQLiteApprovalStore(tmp_path / "harness.sqlite"))
        ],
        validator=JsonSchemaValidator(),
    )
    runs = []
    for _ in range(2):
        paused = await h.start("t", "test", "task")
        assert isinstance(paused, Paused)
        r = paused.requests[0]
        done = await h.resume(
            "t",
            {
                r.approval_id: Decision(
                    approved=True, args_hash=r.args_hash, approver="Mi"
                )
            },
        )
        assert isinstance(done, Finished)
        runs.append(done.run_id)
    assert len(set(runs)) == 2
    events = outbox.read()
    starts = [e["runId"] for e in events if e["type"] == "RUN_STARTED"]
    assert starts == [f"{run}.{segment}" for run in runs for segment in (0, 1)]
    results = [e for e in events if e["type"] == "TOOL_CALL_RESULT"]
    assert len(results) == 2
    assert len({e["toolCallId"] for e in results}) == 2
