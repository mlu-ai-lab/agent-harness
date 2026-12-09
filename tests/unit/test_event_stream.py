"""Ticket #9 (C5): the hosts write a complete AG-UI stream, exactly once.

In-process tests drive PlainHost and LangGraphHost. Crash tests run each host
call in a fresh process (`tests/unit/events_driver.py`) and kill it with
`os._exit` right after a step wrote an event, before its result was saved.
"""

import json
import os
import subprocess
import sys
from collections import Counter

import pytest

from contract.approvals import ApprovalsExtension
from contract.outbox import Outbox
from contract.sqlite import SQLiteApprovalStore, SQLiteOutboxStore
from kernel.agent import Registry, make_agent
from kernel.effects import Decision, RunAgent
from kernel.ports import Finished, Paused
from ports.agui import AgUiSink
from ports.jsonschema import JsonSchemaValidator
from runtimes.langgraph import LangGraphHost
from runtimes.plain import PlainHost
from tests.support import (
    ROOT,
    AutoHuman,
    ExecutionLog,
    MemorySink,
    ScriptBrain,
    ScriptedModel,
    Tools,
    call,
    check_stream,
    spec,
    stores,
)
from tests.unit.events_driver import build


def approve_all(paused):
    return {
        r.approval_id: Decision(approved=True, args_hash=r.args_hash, approver="Mi")
        for r in paused.requests
    }


def ids(by, kind, field="toolCallId"):
    return [e[field] for e in by[kind]]


# PlainHost: one segment.


async def test_plain_stream_is_complete_with_text_calls_and_a_sub_agent(tmp_path):
    host, outbox = build(tmp_path, "plain")
    status = await host.start("t", "test", "task")
    assert isinstance(status, Finished) and status.result.status == "done"
    events = outbox.read()
    by = check_stream(events, finished=1)
    run = status.run_id
    assert events[0] == {"type": "RUN_STARTED", "threadId": "t", "runId": f"{run}.0"}
    assert events[-1]["type"] == "RUN_FINISHED"
    # call_0 repeats across turns and agents; the effect path keeps ids apart.
    assert sorted(ids(by, "TOOL_CALL_START")) == sorted(
        [
            f"{run}/agent:1.0",  # the delegation: no model call id to carry
            f"{run}/tool:1.1/call_1",
            f"{run}/tool:3.0/call_0",
            f"{run}/agent:1.0/tool:1.0/call_0",
        ]
    )
    names = {e["toolCallId"]: e["toolCallName"] for e in by["TOOL_CALL_START"]}
    assert names[f"{run}/agent:1.0"] == "delegate_child"  # as the model called it
    texts = {e["messageId"]: e["delta"] for e in by["TEXT_MESSAGE_CONTENT"]}
    assert texts == {f"{run}/llm:4": "all done", f"{run}/agent:1.0/llm:0": "pausing"}
    [started] = by["SUBAGENT_STARTED"]
    assert started["subagentRunId"] == started["parentToolCallId"] == f"{run}/agent:1.0"
    [finished] = by["SUBAGENT_FINISHED"]
    assert finished["outcome"] == {"type": "success"}


async def test_a_brain_that_shows_nothing_still_gets_every_call_announced(tmp_path):
    host, outbox = build(tmp_path, "plain", showing=False)
    status = await host.start("t", "test", "task")
    by = check_stream(outbox.read(), finished=1)
    run = status.run_id
    names = {e["toolCallId"]: e["toolCallName"] for e in by["TOOL_CALL_START"]}
    assert names[f"{run}/agent:1.0"] == "child"  # the agent, from the effect alone
    assert by["TEXT_MESSAGE_START"] == []  # only a brain can read model text


async def test_rejected_and_denied_calls_get_a_result_from_the_loop(tmp_path):
    db = stores(tmp_path).database
    outbox = Outbox(SQLiteOutboxStore(db))
    brain = ScriptBrain(
        [
            [
                call("missing", effect_id="tool:0.0"),
                call("echo", effect_id="tool:0.1", args={"value": 1}),  # invalid
                call("gated", effect_id="tool:0.2"),
                RunAgent(effect_id="agent:0.3", agent="stranger", task="t"),
            ]
        ],
        tools=[spec(), spec("gated", requires_approval=True)],
    )
    agent = make_agent(brain, extensions=[ApprovalsExtension(SQLiteApprovalStore(db))])
    tools = Tools()
    status = await PlainHost(
        Registry(agents={"test": agent}, run_step_budget=10),
        model=ScriptedModel({}),
        tools=tools,
        human=AutoHuman(approved=False),
        sink=AgUiSink(outbox),
        validator=JsonSchemaValidator(),
    ).start("t", "test", "task")
    assert tools.calls == []
    by = check_stream(outbox.read(), finished=1)
    run = status.run_id
    content = {e["toolCallId"]: e["content"] for e in by["TOOL_CALL_RESULT"]}
    assert content[f"{run}/tool:0.0/call_0"].startswith("invalid_args: Unknown tool")
    assert content[f"{run}/tool:0.1/call_0"].startswith("invalid_args")
    assert content[f"{run}/tool:0.2/call_0"].startswith("permanent: Denied by")
    assert content[f"{run}/agent:0.3"].startswith("invalid_args")


async def test_any_sink_sees_kernel_facts_named_by_ag_ui_type(tmp_path):
    sink = MemorySink()
    host, _ = build(tmp_path, "plain", sink=sink)
    await host.start("t", "test", "task")
    kinds = Counter(e["type"] for e in sink.events)
    assert kinds["RUN_STARTED"] == kinds["RUN_FINISHED"] == 1
    # The gate re-announces calls its model step announced: the outbox dedupes.
    assert kinds["TOOL_CALL_START"] == 8 and kinds["TOOL_CALL_RESULT"] == 4
    assert all("path" in e for e in sink.events)  # run data, not AG-UI ids


# LangGraphHost: one segment per start or resume.


async def test_a_paused_run_streams_one_ag_ui_run_per_segment(tmp_path):
    host, outbox = build(tmp_path, "langgraph")
    paused = await host.start("t", "test", "task")
    assert isinstance(paused, Paused) and paused.segment == 0
    [request] = paused.requests
    first = outbox.read()
    assert first[-1]["type"] == "RUN_FINISHED"
    [interrupt] = first[-1]["outcome"]["interrupts"]
    run = paused.run_id
    assert interrupt["id"] == request.approval_id == "agent:1.0/tool:1.0/ask:0"
    assert interrupt["toolCallId"] == f"{run}/agent:1.0/tool:1.0/call_0"
    assert interrupt["subagentRunId"] == f"{run}/agent:1.0"
    assert interrupt["metadata"]["args_hash"] == request.args_hash
    starts = [e["toolCallId"] for e in first if e["type"] == "TOOL_CALL_START"]
    assert interrupt["toolCallId"] in starts  # the UI saw the call it is asked about
    done = await host.resume("t", approve_all(paused))
    assert isinstance(done, Finished)
    events = outbox.read()
    assert events[: len(first)] == first  # a tailing UI only ever appends
    by = check_stream(events, finished=2)
    assert ids(by, "RUN_STARTED", "runId") == [f"{run}.0", f"{run}.1"]
    assert [e["outcome"]["type"] for e in by["RUN_FINISHED"]] == [
        "interrupt",
        "success",
    ]
    # The child runs in both segments: started in each, suspended in the first,
    # finished once.
    assert ids(by, "SUBAGENT_STARTED", "subagentRunId") == [f"{run}/agent:1.0"] * 2
    assert [e["outcome"] for e in by["SUBAGENT_FINISHED"]] == [
        {"type": "suspended", "interruptIds": [request.approval_id]},
        {"type": "success"},
    ]
    # Text, calls and results once per run, whatever the segments replayed.
    assert len(by["TEXT_MESSAGE_START"]) == 2 and len(by["TOOL_CALL_RESULT"]) == 4


async def test_a_parent_suspended_by_its_child_owns_no_interrupt(tmp_path):
    db = stores(tmp_path).database
    outbox = Outbox(SQLiteOutboxStore(db))
    gated = spec(requires_approval=True)
    brains = [
        ScriptBrain(
            [[RunAgent(effect_id="agent:0.0", agent="middle", task="t")]],
            delegates={"m": "middle"},
        ),
        ScriptBrain(
            [[RunAgent(effect_id="agent:0.0", agent="leaf", task="t")]],
            name="middle",
            delegates={"l": "leaf"},
        ),
        ScriptBrain([[call()]], name="leaf", tools=[gated]),
    ]
    extensions = [ApprovalsExtension(SQLiteApprovalStore(db))]
    agents = [make_agent(b, extensions=extensions) for b in brains]
    host = LangGraphHost(
        Registry(agents={a.brain.name: a for a in agents}, run_step_budget=20),
        model=ScriptedModel({}),
        tools=Tools(),
        sink=AgUiSink(outbox),
        validator=JsonSchemaValidator(),
        database=db,
    )
    paused = await host.start("t", "test", "task")
    run = paused.run_id
    suspended = {
        e["subagentRunId"]: e["outcome"]["interruptIds"]
        for e in outbox.read()
        if e["type"] == "SUBAGENT_FINISHED"
    }
    assert suspended == {
        f"{run}/agent:0.0/agent:0.0": ["agent:0.0/agent:0.0/tool:0.0/ask:0"],
        f"{run}/agent:0.0": [],
    }
    await host.resume("t", approve_all(paused))
    by = check_stream(outbox.read(), finished=2)
    nested = next(
        e for e in by["SUBAGENT_STARTED"] if e["subagentRunId"].count("agent") == 2
    )
    assert nested["parentSubagentRunId"] == f"{run}/agent:0.0"


async def test_plain_and_langgraph_write_the_same_stream_without_a_pause(tmp_path):
    streams = []
    for runtime in ("plain", "langgraph"):
        folder = tmp_path / runtime
        folder.mkdir()
        host, outbox = build(folder, runtime, gated=False)
        status = await host.start("t", "test", "task")
        streams.append(json.dumps(outbox.read()).replace(status.run_id, "RUN"))
    assert streams[0] == streams[1]


# Kills: one process per host call.


def drive(folder, runtime, mode, *, crash=None):
    env = {k: v for k, v in os.environ.items() if k != "CRASH_AT"}
    if crash:
        env["CRASH_AT"] = crash
    process = subprocess.run(
        [sys.executable, "-m", "tests.unit.events_driver", str(folder), runtime, mode],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert process.returncode in (0, 9), process.stderr
    if process.returncode == 9:
        return None
    return json.loads(process.stdout.splitlines()[-1])


def emits(folder):
    """(pid, step path, type) of every emit call, in order, deduped or not."""
    lines = ExecutionLog(folder / "emits.log").path.read_text().splitlines()
    return [tuple(line.split(" ")) for line in lines]


@pytest.mark.crash
def test_events_written_before_a_kill_are_seen_once_after_the_replay(tmp_path):
    # Killed right after the child's model step wrote its first event, before
    # its result was saved (X6): the step runs again and writes the same keys.
    crash = "after_emit:/agent:1.0/llm:0"
    assert drive(tmp_path, "langgraph", "start", crash=crash) is None
    before = Outbox(SQLiteOutboxStore(stores(tmp_path).database)).read()
    assert before[-1]["type"] == "TEXT_MESSAGE_START"  # the rest was never written
    paused = drive(tmp_path, "langgraph", "resume")
    assert paused["status"]["segment"] == 1
    done = drive(tmp_path, "langgraph", "approve")
    assert done["status"]["result"]["status"] == "done"
    counts = ExecutionLog(tmp_path / "executions.log").counts()
    assert counts["llm /agent:1.0/llm:0"] == 2  # the step re-ran
    events = done["events"]
    assert events[: len(before)] == before
    by = check_stream(events, finished=2, dangling=1)  # segment 0 never finished
    assert ids(by, "RUN_STARTED", "runId")[0] not in ids(by, "RUN_FINISHED", "runId")
    assert len(by["TEXT_MESSAGE_START"]) == 2


@pytest.mark.crash
def test_a_re_run_step_folds_and_shows_its_first_answer(tmp_path):
    # Killed after the child's model step wrote its text and its call's start;
    # run again, the model answers with other text and another call id. The
    # stream and the brain both keep the first answer, so the call's events
    # all carry one id.
    crash = "after_TOOL_CALL_START:/agent:1.0/llm:0"
    assert drive(tmp_path, "langgraph", "start", crash=crash) is None
    paused = drive(tmp_path, "langgraph", "resume")
    [request] = paused["status"]["requests"]
    assert (request["target_call_id"], request["args"]) == ("call_0", {"value": "x"})
    done = drive(tmp_path, "langgraph", "approve")
    counts = ExecutionLog(tmp_path / "executions.log").counts()
    assert counts["llm /agent:1.0/llm:0"] == 2  # the step re-ran
    by = check_stream(done["events"], finished=2, dangling=1)
    assert "pausing" in ids(by, "TEXT_MESSAGE_CONTENT", "delta")
    assert not [i for i in ids(by, "TOOL_CALL_START") if i.endswith("call_7")]


@pytest.mark.crash
def test_a_replayed_step_whose_result_was_saved_emits_nothing(tmp_path):
    drive(tmp_path, "langgraph", "start")
    # Killed in the root's last tool step, after every model step was saved.
    assert drive(tmp_path, "langgraph", "approve", crash="after_emit:/tool:3.0") is None
    before = emits(tmp_path)
    killed = {pid for pid, _, _ in before}
    done = drive(tmp_path, "langgraph", "resume")
    replays = [(path, kind) for pid, path, kind in emits(tmp_path) if pid not in killed]
    # Every step that wrote events before the kill and saved its result returns
    # it without running: none writes again. The run's own body ("/") re-runs
    # its loop, whose announcements are already stored, and the step in flight
    # writes its result again.
    saved = {path for _, path, _ in before} - {"/", "/tool:3.0"}
    assert {"/llm:0", "/llm:2", "/agent:1.0", "/agent:1.0/llm:0"} <= saved
    assert not saved & {path for path, _ in replays}
    assert ("/tool:3.0", "TOOL_CALL_RESULT") in replays
    assert {path for path, _ in replays} == {"/", "/tool:3.0", "/llm:4"}
    by = check_stream(done["events"], finished=2, dangling=1)
    assert len(by["TOOL_CALL_RESULT"]) == 4


@pytest.mark.crash
def test_run_started_is_written_only_once_the_run_id_is_saved(tmp_path):
    # Killed right after RUN_STARTED (X9): the resume reads the same run id back.
    assert drive(tmp_path, "langgraph", "start", crash="after_start") is None
    [started] = Outbox(SQLiteOutboxStore(stores(tmp_path).database)).read()
    run_id, segment = started["runId"].rsplit(".", 1)
    assert segment == "0"
    paused = drive(tmp_path, "langgraph", "resume")
    assert paused["status"]["run_id"] == run_id
    assert paused["status"]["requests"][0]["scope"]["run_id"] == run_id
    done = drive(tmp_path, "langgraph", "approve")
    assert done["status"]["run_id"] == run_id
    by = check_stream(done["events"], finished=2, dangling=1)
    assert ids(by, "RUN_STARTED", "runId") == [f"{run_id}.{n}" for n in range(3)]


# What a re-run step folds.


async def test_a_tool_step_returns_the_ledger_outcome_never_a_kept_one(tmp_path):
    # Keeping an earlier `retryable` after a replay claimed and sent would tell
    # the brain nothing was sent (formal-verify RetryableMeansNothingSent), so a
    # tool step's result comes from the ledger, whatever the host has kept.
    from contract.ledger import LedgerExtension
    from contract.sqlite import SQLiteLedgerStore
    from kernel.effects import EffectResult
    from kernel.events import Events
    from kernel.ids import RunScope
    from kernel.steps import ToolStep

    async def stale(scope, outcome):
        return EffectResult(
            effect_id="tool:0.0", error_kind="retryable", error="earlier"
        ).model_dump(mode="json")

    db = stores(tmp_path).database
    step = ToolStep(
        Tools("sent"),
        [LedgerExtension(SQLiteLedgerStore(db))],
        events=Events(MemorySink(), keep=stale),
    )
    scope = RunScope(thread_id="t", run_id="r", path=("tool:0.0",))
    result = await step.run(call("write"), scope, spec("write", risk="write"), 1)
    assert result.error_kind is None and result.value == "sent"
