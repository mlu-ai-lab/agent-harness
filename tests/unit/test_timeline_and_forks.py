"""The fork rules, the timeline and fork log stores, and the observer that
notes the timeline (S8, #51, ADR 0122)."""

import pytest

from contract.forks import ForkSource, check_step, reusable, turn, turns
from contract.observer import AgentSpan
from contract.timeline import TimelineObserver
from contract.version import VersionStamp
from kernel.approval import args_hash
from kernel.effects import (
    AgentResult,
    ApprovalRequest,
    AskHuman,
    CallLLM,
    CallTool,
    Decision,
    EffectResult,
    RunAgent,
    ToolCall,
    Usage,
)
from kernel.ids import RunScope
from kernel.observer import EffectContext
from runtimes.wiring import Backend
from tests.support import backends

# ---- which turn a step belongs to ------------------------------------------------


@pytest.mark.parametrize(
    ("path", "number"),
    [
        (("llm:0",), 1),
        (("tool:1.0",), 2),
        (("agent:2.3",), 3),
        (("tool:1.0/ask:2",), 2),
        (("agent:0.1", "llm:4"), 1),  # a sub-agent's steps share its turn
        (("llm:10",), 11),
        (("version",), None),
        (("pin",), None),
        ((), None),
    ],
)
def test_a_steps_turn_is_its_root_effect_ids_number_counted_from_1(path, number):
    assert turn(path) == number


def test_a_fork_reuses_the_effect_steps_of_its_first_k_turns_at_any_depth():
    assert reusable(("llm:1",), 2)
    assert reusable(("tool:1.0/ask:0",), 2)
    assert reusable(("agent:1.0", "tool:3.1"), 2)
    assert not reusable(("llm:2",), 2)  # turn 3
    assert not reusable(("version",), 2)  # runs again: a new stamp
    assert not reusable(("agent:0.0", "version"), 2)
    assert not reusable(("agent:0.0", "pin"), 2)
    assert not reusable(("llm:0", "outcome"), 2)  # part of its model step


def test_a_runs_turns_are_counted_by_its_root_model_calls():
    paths = [("llm:0",), ("tool:0.0",), ("agent:1.0", "llm:5"), ("llm:1",)]
    assert turns(paths) == 2
    assert turns([]) == 0


@pytest.mark.parametrize("bad", [0, -1, 1.0, "2", True, None])
def test_from_step_is_a_whole_turn_count_from_1(bad):
    with pytest.raises(ValueError, match="from_step"):
        check_step(bad)
    assert check_step(3) == 3


# ---- the stores, on both backends ------------------------------------------------


def scope(*path, thread="t", run="r"):
    return RunScope(thread_id=thread, run_id=run, path=path)


@pytest.mark.parametrize("tmp_stores", backends(None), indirect=True)
def test_the_timeline_keeps_facts_in_first_noted_order(tmp_stores):
    timeline = Backend(tmp_stores.database).timeline
    timeline.note(scope("llm:0"), "started", {"attempt": 1}, first=False)
    timeline.note(scope("tool:0.0"), "started", {"attempt": 1}, first=False)
    timeline.note(scope("llm:0"), "started", {"attempt": 2}, first=False)  # replaces
    timeline.note(scope(), "agent", {"trace_id": "a"}, first=True)
    timeline.note(scope(), "agent", {"trace_id": "b"}, first=True)  # first kept
    timeline.note(scope("llm:0", thread="other"), "started", {}, first=False)

    facts = timeline.facts("t")
    assert [(f.path, f.kind, f.fact) for f in facts] == [
        (("llm:0",), "started", {"attempt": 2}),
        (("tool:0.0",), "started", {"attempt": 1}),
        ((), "agent", {"trace_id": "a"}),
    ]
    assert {f.run_id for f in facts} == {"r"}


@pytest.mark.parametrize("tmp_stores", backends(None), indirect=True)
def test_timeline_and_fork_rows_carry_their_threads_tenant(tmp_stores):
    stores = Backend(tmp_stores.database)
    stores.owners.claim("mine", tenant_id="acme", user_id="alice")
    stores.timeline.note(scope(thread="mine"), "agent", {}, first=True)
    stores.timeline.note(scope(thread="loose"), "agent", {}, first=True)
    assert len(stores.timeline.facts("mine", tenant_id="acme")) == 1
    assert stores.timeline.facts("mine", tenant_id="globex") == []
    assert stores.timeline.facts("loose", tenant_id="acme") == []
    assert len(stores.timeline.facts("loose")) == 1


@pytest.mark.parametrize("tmp_stores", backends(None), indirect=True)
def test_the_fork_log_keeps_each_forks_first_source(tmp_stores):
    forks = Backend(tmp_stores.database).forks
    source = ForkSource(thread_id="orig", run_id="r0", from_step=2)
    forks.put("new", "r1", source)
    forks.put("new", "r1", source.model_copy(update={"from_step": 3}))
    assert forks.source("r1") == source
    assert forks.source("r0") is None


# ---- the observer ----------------------------------------------------------------


class Notes:
    def __init__(self):
        self.notes = []

    def note(self, scope, kind, fact, *, first):
        self.notes.append((scope.path, kind, fact, first))

    def facts(self, thread_id, *, tenant_id=None):
        return []


def ctx(*path, attempt=1):
    return EffectContext(thread_id="t", run_id="r", path=path, attempt=attempt)


def test_the_observer_notes_each_step_as_it_starts_and_ends():
    notes = Notes()
    watch = TimelineObserver(notes)
    call = CallTool(effect_id="tool:0.0", call=ToolCall(id="c", name="send", args={}))
    watch.effect_started(ctx("tool:0.0", attempt=2), call)
    failed = EffectResult(effect_id="tool:0.0", error_kind="unknown_outcome", error="x")
    watch.effect_finished(ctx("tool:0.0", attempt=2), call, failed, Usage())
    llm = CallLLM(effect_id="llm:0", messages=[])
    charged = {"message": {}, "lost": Usage(cost_usd=1).model_dump(mode="json")}
    answer = EffectResult(effect_id="llm:0", value=charged)
    watch.effect_finished(ctx("llm:0"), llm, answer, Usage(input=3))
    child = RunAgent(effect_id="agent:0.1", agent="helper", task="t")
    stopped = AgentResult(status="stopped", answer=None, steps=1)
    watch.effect_finished(
        ctx("agent:0.1"),
        child,
        EffectResult(effect_id="agent:0.1", value=stopped.model_dump(mode="json")),
        Usage(),
    )

    (path, kind, started, first), *ended = notes.notes
    assert (path, kind, first) == (("tool:0.0",), "started", False)
    assert started["tool"] == "send" and started["attempt"] == 2
    assert started["args_hash"] == args_hash("send", {})
    assert [(p, k, f["status"]) for p, k, f, _ in ended] == [
        (("tool:0.0",), "finished", "unknown_outcome"),
        (("llm:0",), "finished", "ok"),
        (("agent:0.1",), "finished", "stopped"),  # the child's own status
    ]
    model = ended[1][2]
    assert Usage.model_validate(model["usage"]) == Usage(input=3)
    assert Usage.model_validate(model["lost"]) == Usage(cost_usd=1)


def test_the_observer_notes_stamps_and_who_answered_when():
    notes = Notes()
    watch = TimelineObserver(notes)
    stamp = VersionStamp(
        agent="lead", prompt_hash="p", model=None, tool_schemas={}, skills={},
        state_version=1,
    )  # fmt: skip
    span = AgentSpan(trace_id="1" * 32, span_id="2" * 16, started_at=1)
    watch.agent_span(scope(), span, stamp)
    request = ApprovalRequest(
        approval_id="tool:0.0/ask:0",
        scope=scope("tool:0.0"),
        target_call_id="c",
        tool="send",
        args={},
        args_hash="h",
    )
    watch.human_asked(ctx("tool:0.0/ask:0"), request, 10.0)
    decision = Decision(approved=False, args_hash="h", approver="Mi", message="no")
    watch.human_answered(ctx("tool:0.0/ask:0"), request, decision, 12.5)
    ask = AskHuman(effect_id="tool:0.0/ask:1", request=request)
    stale = EffectResult(effect_id=ask.effect_id, error_kind="retryable", error="old")
    watch.effect_finished(ctx("tool:0.0/ask:1"), ask, stale, Usage())

    [agent, asked, answered, gone] = notes.notes
    assert agent[1:3] == (
        "agent",
        {
            "trace_id": "1" * 32,
            "span_id": "2" * 16,
            "stamp": stamp.model_dump(mode="json"),
        },
    )
    assert asked[1] == "asked" and asked[2]["id"] == "tool:0.0/ask:0"
    assert (asked[2]["tool"], asked[2]["at"]) == ("send", 10.0)
    assert answered[1] == "answered" and answered[2] == {
        "approved": False,
        "approver": "Mi",
        "message": "no",
        "at": 12.5,
    }
    assert gone[1] == "stale" and gone[2]["error"] == "old"
    assert all(first for *_, first in notes.notes)
