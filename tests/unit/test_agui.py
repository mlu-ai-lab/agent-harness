"""Ticket #9 (C5, C2): the AG-UI port maps kernel facts, interrupts and resumes."""

import pytest
from ag_ui.core import Interrupt
from pydantic import ValidationError

from contract.approvals import args_hash, review
from contract.outbox import Outbox
from contract.sqlite import SQLiteOutboxStore
from kernel.brain import Pins, SkillPin
from kernel.effects import AgentResult, ApprovalRequest, EffectResult, RunAgent
from kernel.events import Events
from kernel.ids import RunScope
from ports.agui import AgUiSink, decision_from_resume, to_interrupt
from tests.support import EVENT, check_stream


def request(path=("agent:0.1", "tool:0.0"), **changes):
    values = {
        "approval_id": "/".join(path) + "/ask:0",
        "scope": RunScope(thread_id="t", run_id="r", path=path),
        "target_call_id": "call_0",
        "tool": "pause",
        "args": {"campaign": "spring"},
        "args_hash": args_hash("pause", {"campaign": "spring"}),
        "reason": "pause requires approval",
        "expires_at": 0.0,
    }
    return ApprovalRequest(**(values | changes))


def entry(status="resolved", **payload):
    return {"interruptId": "agent:0.1/tool:0.0/ask:0", "status": status} | (
        {"payload": payload} if payload else {}
    )


# Interrupts.


def test_an_interrupt_names_the_gated_call_its_sub_agent_and_arguments():
    event = to_interrupt(request())
    Interrupt.model_validate(event)
    assert event["id"] == "agent:0.1/tool:0.0/ask:0"  # what Host.resume keys by
    assert event["toolCallId"] == "r/agent:0.1/tool:0.0/call_0"
    assert event["subagentRunId"] == "r/agent:0.1"
    assert event["reason"] == "tool_approval"
    assert event["message"] == "pause requires approval"
    assert event["expiresAt"] == "1970-01-01T00:00:00+00:00"
    assert event["metadata"] == {
        "tool": "pause",
        "args": {"campaign": "spring"},
        "args_hash": request().args_hash,
    }
    assert set(event["responseSchema"]["required"]) >= {"approved", "args_hash"}


def test_a_root_agent_interrupt_has_no_sub_agent_and_unstamped_has_no_expiry():
    event = to_interrupt(request(path=("tool:0.0",), expires_at=None))
    assert "subagentRunId" not in event and "expiresAt" not in event
    assert event["toolCallId"] == "r/tool:0.0/call_0"


# Resumes.


def test_a_resolved_entry_is_a_typed_decision():
    shown = request()
    decision = decision_from_resume(
        entry(approved=True, args_hash=shown.args_hash, approver="Mi", extra=1)
    )
    assert review(shown, decision) == "approved" and decision.approver == "Mi"


@pytest.mark.parametrize(
    "payload",
    [
        {"approved": "yes", "args_hash": "h", "approver": "Mi"},  # no coercion
        {"approved": True, "args_hash": "h"},  # who answered is required
        {},
    ],
)
def test_a_resolved_entry_without_a_typed_decision_raises(payload):
    with pytest.raises(ValidationError):
        decision_from_resume(entry(**payload))


def test_a_cancel_is_a_denial_whatever_the_payload_says():
    shown = request()
    decision = decision_from_resume(
        entry("cancelled", approved=True, args_hash=shown.args_hash, approver="Mi")
    )
    assert not decision.approved and review(shown, decision) == "denied"


def test_a_bare_cancel_denies_the_open_request_it_answers():
    shown = request()
    bare = decision_from_resume(entry("cancelled"), request=shown)
    assert review(shown, bare) == "denied" and bare.message == "cancelled"
    # Without the request its hash is unknown: stale, so asked again (fail closed).
    assert review(shown, decision_from_resume(entry("cancelled"))) == "stale"


def test_an_entry_for_another_interrupt_is_refused():
    with pytest.raises(ValueError, match="answers"):
        decision_from_resume(entry("cancelled"), request=request(approval_id="other"))


def test_an_approval_never_takes_its_hash_from_the_request():
    with pytest.raises(ValidationError):
        decision_from_resume(entry(approved=True, approver="Mi"), request=request())


# Facts to events.


def stream(tmp_path):
    outbox = Outbox(SQLiteOutboxStore(tmp_path / "harness.sqlite"))
    return Events(AgUiSink(outbox)), outbox


def scope(*path):
    return RunScope(thread_id="t", run_id="r", path=path)


def test_every_fact_maps_to_a_valid_ag_ui_event_with_lined_up_ids(tmp_path):
    events, outbox = stream(tmp_path)
    child = RunAgent(effect_id="agent:0.0", agent="fixer", task="pause it")
    events.run_started(scope(), 0)
    events.announce(scope(), ("agent:0.0",), None, "delegate_fixer", {"task": "x"})
    events.subagent_started(scope("agent:0.0"), child, 0)
    pins = Pins(
        skills={
            "funnel": SkillPin(
                name="funnel", description="d", version="v1", trusted=True, files={}
            )
        }
    )
    events.pinned(scope("agent:0.0", "pin"), pins)
    events.announce(
        scope("agent:0.0", "llm:0"),
        ("agent:0.0", "tool:0.0"),
        "call_0",
        "pause",
        {"campaign": "spring"},
    )
    events.subagent_suspended(scope("agent:0.0"), 0, ["agent:0.0/tool:0.0/ask:0"])
    events.run_paused(scope(), 0, [request(path=("agent:0.0", "tool:0.0"))])
    events.run_started(scope(), 1)
    events.subagent_started(scope("agent:0.0"), child, 1)
    ok = EffectResult(effect_id="tool:0.0", value={"paused": True})
    events.result(
        scope("agent:0.0", "tool:0.0"), ("agent:0.0", "tool:0.0"), "call_0", ok
    )
    done = AgentResult(status="done", answer="paused", steps=2)
    events.subagent_ended(
        scope("agent:0.0"),
        EffectResult(effect_id="agent:0.0", value=done.model_dump(mode="json")),
    )
    events.run_finished(scope(), 1, AgentResult(status="done", answer="ok", steps=3))
    stored = outbox.read()
    for event in stored:
        EVENT.validate_python(event)
    by = check_stream(stored, finished=2)
    assert [e["runId"] for e in by["RUN_STARTED"]] == ["r.0", "r.1"]
    assert by["SUBAGENT_STARTED"][0]["parentToolCallId"] == "r/agent:0.0"
    assert by["SUBAGENT_STARTED"][0]["subagentRunId"] == "r/agent:0.0"
    start = next(e for e in by["TOOL_CALL_START"] if e["toolCallName"] == "pause")
    assert start["toolCallId"] == "r/agent:0.0/tool:0.0/call_0"
    # No parentMessageId: R1 compares streams across hosts with every
    # runtime-generated id normalised except that one.
    assert "parentMessageId" not in start
    assert start["subagentRunId"] == "r/agent:0.0"
    suspended, success = by["SUBAGENT_FINISHED"]
    assert suspended["outcome"] == {
        "type": "suspended",
        "interruptIds": ["agent:0.0/tool:0.0/ask:0"],
    }
    assert success["result"] == "paused"
    paused = by["RUN_FINISHED"][0]["outcome"]["interrupts"][0]
    assert paused["toolCallId"] == start["toolCallId"]
    assert paused["subagentRunId"] == success["subagentRunId"]
    results = {e["toolCallId"]: e["content"] for e in by["TOOL_CALL_RESULT"]}
    assert results == {start["toolCallId"]: '{"paused": true}', "r/agent:0.0": "paused"}
    assert by["CUSTOM"][0]["value"] == {"funnel": {"version": "v1", "trusted": True}}


def test_a_stopped_child_is_a_sub_agent_error_and_its_call_gets_the_error(tmp_path):
    events, outbox = stream(tmp_path)
    stopped = AgentResult(status="stopped", answer=None, steps=1, error="budget")
    events.subagent_ended(
        scope("agent:0.0"),
        EffectResult(
            effect_id="agent:0.0",
            value=stopped.model_dump(mode="json"),
            error_kind="permanent",
            error="sub-agent stopped: budget",
        ),
    )
    error, result = outbox.read()
    assert error == {
        "type": "SUBAGENT_ERROR",
        "subagentRunId": "r/agent:0.0",
        "message": "budget",
        "code": "stopped",
    }
    assert result["content"] == "permanent: sub-agent stopped: budget"


def test_without_a_sink_events_are_dropped():
    Events(None).run_started(scope(), 0)  # nothing to write to, nothing raised
