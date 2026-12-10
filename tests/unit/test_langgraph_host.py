"""Ticket #8 (R1): LangGraphHost runs the kernel loop durably on SQLite.

In-process tests drive the host through `start`/`resume`. Crash tests run each
call in a fresh process (`tests/unit/langgraph_driver.py`) and kill it with
`os._exit` at a labelled point inside a test double.
"""

import asyncio
import json
import os
import signal
import subprocess
import sys
import threading
import time
from collections import Counter

import pytest

from contract.approvals import ApprovalsExtension
from contract.sqlite import SQLiteApprovalStore, SQLiteAttemptStore
from kernel.agent import Registry, make_agent
from kernel.batch import BrainError
from kernel.brain import Pins
from kernel.effects import CallLLM, ModelFailure, RunAgent
from kernel.ports import Finished, Paused
from ports.jsonschema import JsonSchemaValidator
from runtimes.langgraph import LangGraphHost, ThreadBusy
from runtimes.plain import PlainHost
from tests.support import (
    ROOT,
    AutoHuman,
    ExecutionLog,
    FakeCredentials,
    FakeService,
    ScriptBrain,
    ScriptedModel,
    Tools,
    approve,
    call,
    response,
    run_module,
    spec,
    stores,
)

GATED = spec(requires_approval=True)


def make_host(tmp_path, brains, *, runtime=LangGraphHost, **options):
    db = stores(tmp_path).database
    extensions = options.pop(
        "extensions", [ApprovalsExtension(SQLiteApprovalStore(db))]
    )
    agents = [make_agent(b, extensions=extensions) for b in brains]
    options.setdefault("model", ScriptedModel({}))
    options.setdefault("tools", Tools())
    return runtime(
        Registry(agents={a.brain.name: a for a in agents}, run_step_budget=50),
        validator=JsonSchemaValidator(),
        database=db,
        **options,
    )


# Running and finishing.


async def test_a_run_gives_the_same_result_and_calls_as_plain_host(tmp_path):
    def brains():
        parent = ScriptBrain(
            [
                [CallLLM(effect_id="llm:0", messages=[])],
                [
                    RunAgent(effect_id="agent:1.0", agent="child", task="t"),
                    call(effect_id="tool:1.1", args={"value": "p"}),
                ],
            ],
            tools=[spec()],
            delegates={"d": "child"},
        )
        child = ScriptBrain([[call(args={"value": "c"})]], name="child", tools=[spec()])
        return [parent, child]

    script = {("llm:0",): response("hi")}
    seen = []
    for runtime, folder in [(PlainHost, "plain"), (LangGraphHost, "langgraph")]:
        (tmp_path / folder).mkdir()
        model, tools = ScriptedModel(script), Tools()
        human = AutoHuman() if runtime is PlainHost else None
        status = await make_host(
            tmp_path / folder,
            brains(),
            runtime=runtime,
            model=model,
            tools=tools,
            human=human,
        ).start("t", "test", "task")
        assert isinstance(status, Finished)
        calls = sorted((ctx.scope.path, c.args["value"]) for c, ctx in tools.calls)
        seen.append((status.result, [r.path for r in model.requests], calls))
    assert seen[0] == seen[1]
    assert seen[1][2] == [(("agent:1.0", "tool:0.0"), "c"), (("tool:1.1",), "p")]


async def test_each_step_counts_its_attempt_first_and_pin_and_version_are_steps(
    tmp_path,
):
    events = []

    class Attempts(SQLiteAttemptStore):
        def increment(self, scope):
            attempt = super().increment(scope)
            events.append(("attempt", scope.path, attempt))
            return attempt

    class Model(ScriptedModel):
        async def complete(self, request):
            events.append(("model", request.path))
            return await super().complete(request)

    class Pinner:
        def pin(self, scope, skills):
            events.append(("pin", scope.path))
            return Pins()

    brain = ScriptBrain(
        [[CallLLM(effect_id="llm:0", messages=[])], [call()]], tools=[GATED]
    )
    h = make_host(
        tmp_path,
        [brain],
        model=Model({("llm:0",): response("x")}),
        attempts=Attempts(tmp_path / "harness.sqlite"),
        pinner=Pinner(),
    )
    paused = await h.start("t", "test", "task")
    await h.resume("t", {paused.requests[0].approval_id: approve(paused.requests[0])})
    assert events[:5] == [
        ("attempt", ("pin",), 1),
        ("pin", ("pin",)),
        ("attempt", ("version",), 1),
        ("attempt", ("llm:0",), 1),
        ("model", ("llm:0",)),
    ]
    attempts = [(e[1], e[2]) for e in events if e[0] == "attempt"]
    # Finished steps never re-enter; the question re-enters after its pause.
    assert attempts[3:] == [
        (("tool:0.0/ask:0",), 1),
        (("tool:0.0/ask:0",), 2),
        (("tool:0.0",), 1),
    ]


async def test_no_langgraph_retry_after_an_unexpected_model_error(tmp_path):
    model = ScriptedModel({("llm:0",): ConnectionError("reset")})
    h = make_host(
        tmp_path,
        [ScriptBrain([[CallLLM(effect_id="llm:0", messages=[])]])],
        model=model,
    )
    with pytest.raises(ConnectionError):
        await h.start("t", "test", "task")
    assert len(model.requests) == 1


async def test_a_model_failure_fails_the_agent_without_a_retry(tmp_path):
    model = ScriptedModel({("llm:0",): ModelFailure("retryable", "exhausted")})
    h = make_host(
        tmp_path,
        [ScriptBrain([[CallLLM(effect_id="llm:0", messages=[])]])],
        model=model,
    )
    status = await h.start("t", "test", "task")
    assert status.result.status == "failed" and "exhausted" in status.result.error
    assert len(model.requests) == 1


async def test_a_run_that_raised_is_over_and_a_new_start_runs(tmp_path):
    class FailsOnce(ScriptBrain):
        failed = False

        def decide(self, state):
            if not FailsOnce.failed:
                FailsOnce.failed = True
                raise BrainError("bug")
            return super().decide(state)

    h = make_host(tmp_path, [FailsOnce()])
    with pytest.raises(BrainError):
        await h.start("t", "test", "one")
    with pytest.raises(RuntimeError, match="no run to resume"):
        await h.resume("t", {})  # replaying won't fix it (K2)
    assert isinstance(await h.start("t", "test", "two"), Finished)


# Pause and resume.


async def test_one_pause_carries_the_parents_and_its_childs_questions(tmp_path):
    parent = ScriptBrain(
        [
            [
                RunAgent(effect_id="agent:0.0", agent="child", task="t"),
                call(effect_id="tool:0.1"),
            ]
        ],
        tools=[GATED],
        delegates={"d": "child"},
    )
    child = ScriptBrain([[call()]], name="child", tools=[GATED])
    tools = Tools()
    h = make_host(tmp_path, [parent, child], tools=tools)
    paused = await h.start("t", "test", "task")
    assert [r.approval_id for r in paused.requests] == [
        "agent:0.0/tool:0.0/ask:0",
        "tool:0.1/ask:0",
    ]
    done = await h.resume("t", {r.approval_id: approve(r) for r in paused.requests})
    assert isinstance(done, Finished) and len(tools.calls) == 2


async def test_a_coerced_answer_is_not_a_decision_and_is_asked_again(tmp_path):
    tools = Tools()
    h = make_host(tmp_path, [ScriptBrain([[call()]], tools=[GATED])], tools=tools)
    paused = await h.start("t", "test", "task")
    [request] = paused.requests
    loose = approve(request).model_dump() | {"approved": "yes"}
    again = await h.resume("t", {request.approval_id: loose})
    assert isinstance(again, Paused) and tools.calls == []
    assert again.requests == paused.requests  # same id, same `expires_at`
    assert again.segment == paused.segment + 1


async def test_a_denial_reaches_the_brain_and_the_tool_never_runs(tmp_path):
    tools, brain = Tools(), ScriptBrain([[call()]], tools=[GATED])
    h = make_host(tmp_path, [brain], tools=tools)
    [request] = (await h.start("t", "test", "task")).requests
    done = await h.resume(
        "t", {request.approval_id: approve(request, approved=False, message="no")}
    )
    assert isinstance(done, Finished) and tools.calls == []
    assert brain.folded[0][0].error_kind == "permanent"
    assert "no" in brain.folded[0][0].error


async def test_answers_for_ids_that_are_not_open_are_ignored(tmp_path):
    h = make_host(tmp_path, [ScriptBrain([[call()]], tools=[GATED])])
    paused = await h.start("t", "test", "task")
    again = await h.resume("t", {"tool:9.9/ask:0": approve(paused.requests[0])})
    assert isinstance(again, Paused) and again.requests == paused.requests


async def test_resume_needs_an_unfinished_run(tmp_path):
    h = make_host(tmp_path, [ScriptBrain()])
    with pytest.raises(RuntimeError):
        await h.resume("t", {})
    first = await h.start("t", "test", "task")
    with pytest.raises(RuntimeError):
        await h.resume("t", {})
    second = await h.start("t", "test", "task")
    assert first.run_id != second.run_id


# Single execution in one process.


async def test_a_second_call_on_a_running_thread_is_refused_and_never_overlaps(
    tmp_path,
):
    entered, release = asyncio.Event(), asyncio.Event()
    live, most = Counter(), Counter()

    class Blocking(Tools):
        async def run(self, call, ctx):
            thread = ctx.scope.thread_id
            live[thread] += 1
            most[thread] = max(most[thread], live[thread])
            if thread == "t":
                entered.set()
                await release.wait()
            live[thread] -= 1
            return "ok"

    h = make_host(tmp_path, [ScriptBrain([[call()]], tools=[spec()])], tools=Blocking())
    first = asyncio.create_task(h.start("t", "test", "task"))
    await entered.wait()
    with pytest.raises(ThreadBusy):
        await h.start("t", "test", "task")
    with pytest.raises(ThreadBusy):
        await h.resume("t", {})
    other = make_host(
        tmp_path, [ScriptBrain([[call()]], tools=[spec()])], tools=Blocking()
    )
    assert isinstance(
        await other.start("u", "test", "task"), Finished
    )  # other threads run
    release.set()
    assert isinstance(await first, Finished)
    assert most == Counter({"t": 1, "u": 1})


async def test_a_cancelled_caller_keeps_the_thread_until_its_steps_stop(tmp_path):
    entered, release, done = threading.Event(), threading.Event(), threading.Event()

    class InThread(Tools):
        """A step whose work runs in a thread, which cancelling can't stop."""

        async def run(self, call, ctx):
            def work():
                entered.set()
                release.wait(30)
                done.set()

            await asyncio.to_thread(work)
            return "ok"

    brain = ScriptBrain([[call()]], tools=[spec()])
    h = make_host(tmp_path, [brain], tools=InThread())
    first = asyncio.create_task(h.start("t", "test", "task"))
    await asyncio.to_thread(entered.wait, 30)
    first.cancel()
    await asyncio.sleep(0.1)
    with pytest.raises(ThreadBusy):  # the step still runs, so nobody may replay it
        await h.resume("t", {})
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await first
    assert done.is_set()
    assert isinstance(await h.start("t", "test", "again"), Finished)


# Fresh processes and real kills.


def drive(folder, scenario, mode, answers=None, *, crash=None):
    answers = json.dumps(answers or {})
    module = "tests.unit.langgraph_driver"
    return run_module(module, folder, scenario, mode, answers, crash=crash)


def approvals(result, which=None):
    requests = result["status"]["requests"]
    return {
        r["approval_id"]: {
            "approved": True,
            "args_hash": r["args_hash"],
            "approver": "Mi",
        }
        for r in requests
        if which is None or which in r["approval_id"]
    }


def log(folder):
    return ExecutionLog(folder / "executions.log").counts()


@pytest.mark.crash
@pytest.mark.parametrize(
    "crash,repeats",
    [
        ("before_tool:/tool:1.0", "tool /tool:1.0"),  # right after llm:0 returned
        ("after_llm:/llm:2", "llm /llm:2"),  # right after the tool's step returned
        ("after_tool:/tool:1.0", "tool /tool:1.0"),  # after the side effect
    ],
)
def test_a_kill_repeats_only_the_step_in_flight(tmp_path, crash, repeats):
    assert drive(tmp_path, "steps", "start", crash=crash) is None
    refused = drive(tmp_path, "steps", "start")
    assert refused["error"] == "RuntimeError" and "unfinished" in refused["message"]
    done = drive(tmp_path, "steps", "resume")
    assert done["status"]["result"]["status"] == "done"
    expected = Counter({"llm /llm:0": 1, "tool /tool:1.0": 1, "llm /llm:2": 1})
    assert log(tmp_path) == expected + Counter([repeats])
    # The repeated write reaches the service under its key once (C1).
    assert len(FakeService(tmp_path / "service.sqlite").actions()) == 1


@pytest.mark.crash
@pytest.mark.parametrize(
    "crash,runs",
    [
        ("after_secret:/tool:1.0", 2),  # killed inside the step: it runs again
        ("after_llm:/llm:2", 1),  # the step was saved: the replay serves its result
    ],
)
def test_a_secret_is_looked_up_inside_the_tool_step(tmp_path, crash, runs):
    """K6: the lookup belongs to the tool's durable step, so it happens exactly as
    often as the step runs, each time with the handle saved at start."""
    assert drive(tmp_path, "secret", "start", crash=crash) is None
    done = drive(tmp_path, "secret", "resume")  # nothing re-supplied
    assert done["status"]["result"]["status"] == "done"
    lines = (tmp_path / "executions.log").read_text().splitlines()
    steps = [i for i, line in enumerate(lines) if line == "tool /tool:1.0"]
    lookups = [i for i, line in enumerate(lines) if line.startswith("secret ")]
    assert len(steps) == runs
    assert lookups == [i + 1 for i in steps]  # each right after its step began
    assert {lines[i] for i in lookups} == {"secret user:42 token"}
    sentinel = FakeCredentials.sentinel("token", "user:42")
    assert not [
        p
        for p in tmp_path.rglob("*")
        if p.is_file() and sentinel in p.read_text("latin-1")
    ]


@pytest.mark.crash
def test_a_killed_run_is_compared_with_the_new_code_before_it_goes_on(tmp_path):
    assert drive(tmp_path, "steps", "start", crash="after_tool:/tool:1.0") is None
    refused = drive(tmp_path, "steps_new_model", "resume")
    assert refused["error"] == "VersionChanged" and "model" in refused["message"]
    done = drive(tmp_path, "steps_new_model", "resume-accept")
    assert done["status"]["result"]["status"] == "done"
    # The refused resume ran nothing; the accepted one repeated the step in flight.
    expected = Counter({"llm /llm:0": 1, "tool /tool:1.0": 2, "llm /llm:2": 1})
    assert log(tmp_path) == expected


@pytest.mark.crash
def test_a_child_started_after_a_resume_is_compared_after_a_kill(tmp_path):
    paused = drive(tmp_path, "late_child", "start")
    crash = "before_tool:/agent:1.0/tool:0.0"
    assert (
        drive(tmp_path, "late_child", "resume", approvals(paused), crash=crash) is None
    )
    # The killed segment's answered question is still in the saved state.
    refused = drive(tmp_path, "late_child_new_model", "resume")
    assert refused["error"] == "VersionChanged" and "model" in refused["message"]
    done = drive(tmp_path, "late_child_new_model", "resume-accept")
    assert done["status"]["result"]["status"] == "done"


@pytest.mark.crash
def test_parallel_children_join_their_own_results_after_a_kill(tmp_path):
    assert (
        drive(tmp_path, "children", "start", crash="after_tool:/agent:0.1/tool:1.0")
        is None
    )
    before = log(tmp_path)
    done = drive(tmp_path, "children", "resume")
    assert done["status"]["result"]["answer"] == [
        ["left via /agent:0.0/tool:3.0"],
        ["right via /agent:0.1/tool:3.0"],
    ]
    after = log(tmp_path)
    assert after["tool /agent:0.1/tool:1.0"] == 2
    assert all(after[key] == 1 for key in after if key != "tool /agent:0.1/tool:1.0")
    assert all(before[key] == 1 for key in before)


@pytest.mark.crash
def test_pause_and_resume_across_processes_with_typed_decisions(tmp_path):
    paused = drive(tmp_path, "approvals", "start")
    first, second = (r["approval_id"] for r in paused["status"]["requests"])
    answers = approvals(paused)
    partial = drive(tmp_path, "approvals", "resume", {first: answers[first]})
    assert [r["approval_id"] for r in partial["status"]["requests"]] == [second]
    assert partial["status"]["run_id"] == paused["status"]["run_id"]
    invalid = drive(tmp_path, "approvals", "resume", {second: {"approved": "nonsense"}})
    assert invalid["status"]["requests"] == partial["status"]["requests"]
    refused = drive(tmp_path, "approvals", "start")
    assert refused["error"] == "RuntimeError" and "paused" in refused["message"]
    done = drive(tmp_path, "approvals", "resume", {second: answers[second]})
    assert done["status"]["run_id"] == paused["status"]["run_id"]
    assert done["status"]["result"]["answer"] == ["a via /tool:0.0", "b via /tool:0.1"]
    assert [p["status"]["segment"] for p in (paused, partial, invalid)] == [0, 1, 2]


@pytest.mark.crash
def test_parallel_children_pause_once_and_join_after_a_kill(tmp_path):
    paused = drive(tmp_path, "parallel_approvals", "start")
    assert [r["approval_id"] for r in paused["status"]["requests"]] == [
        "agent:0.0/tool:0.0/ask:0",
        "agent:0.1/tool:0.0/ask:0",
    ]
    left = approvals(paused, "agent:0.0")
    crash = "after_tool:/agent:0.0/tool:0.0"
    assert drive(tmp_path, "parallel_approvals", "resume", left, crash=crash) is None
    again = drive(tmp_path, "parallel_approvals", "resume")
    assert [r["approval_id"] for r in again["status"]["requests"]] == [
        "agent:0.1/tool:0.0/ask:0"
    ]
    done = drive(tmp_path, "parallel_approvals", "resume", approvals(again))
    assert done["status"]["result"]["answer"] == [
        ["left via /agent:0.0/tool:0.0"],
        ["right via /agent:0.1/tool:0.0"],
    ]
    service = FakeService(tmp_path / "service.sqlite")
    assert [campaign for _, campaign in service.actions()] in (
        ["left", "right"],
        ["right", "left"],
    )
    assert len(service.calls()) == 3  # left's idempotent retry used the same key


@pytest.mark.crash
def test_answers_delivered_before_a_kill_are_not_lost(tmp_path):
    paused = drive(tmp_path, "parallel_approvals", "start")
    both = approvals(paused)
    # Killed right after the first of the two answers is recorded.
    assert (
        drive(tmp_path, "parallel_approvals", "resume", both, crash="recorded") is None
    )
    done = drive(tmp_path, "parallel_approvals", "resume")
    assert done["status"]["result"]["answer"] == [
        ["left via /agent:0.0/tool:0.0"],
        ["right via /agent:0.1/tool:0.0"],
    ]
    assert done["status"]["run_id"] == paused["status"]["run_id"]


@pytest.mark.crash
def test_a_failed_model_call_is_saved_like_any_finished_step(tmp_path):
    assert (
        drive(tmp_path, "model_failure", "start", crash="before_tool:/tool:0.1") is None
    )
    done = drive(tmp_path, "model_failure", "resume")
    assert done["status"]["result"]["status"] == "failed"
    assert "provider down" in done["status"]["result"]["error"]
    assert log(tmp_path)["llm /llm:0"] == 1  # the saved failure, not a second call
    assert log(tmp_path)["tool /tool:0.1"] == 2


@pytest.mark.crash
def test_a_kill_before_any_effect_keeps_the_run_id(tmp_path):
    assert drive(tmp_path, "first_step", "start", crash="pin") is None
    done = drive(tmp_path, "first_step", "resume")
    pins = [
        line.split()[1]
        for line in (tmp_path / "executions.log").read_text().splitlines()
        if line.startswith("pin ")
    ]
    assert pins == [done["status"]["run_id"]] * 2


def spawn(folder, mode):
    return subprocess.Popen(
        [
            sys.executable,
            "-m",
            "tests.unit.langgraph_driver",
            str(folder),
            "blocking",
            mode,
        ],
        cwd=ROOT,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )


def wait_for(predicate, timeout=30):
    deadline = time.monotonic() + timeout
    while not predicate():
        assert time.monotonic() < deadline, "timed out"
        time.sleep(0.05)


def entries(folder):
    path = folder / "executions.log"
    lines = path.read_text().splitlines() if path.exists() else []
    return [
        line.split()[0] + " " + line.split()[-1]
        for line in lines
        if line.split()[0] in ("enter", "exit")
    ]


@pytest.mark.crash
def test_a_stopped_process_is_never_overlapped_by_a_replay(tmp_path):
    holder = spawn(tmp_path, "start")
    try:
        wait_for(lambda: entries(tmp_path))
        os.kill(holder.pid, signal.SIGSTOP)  # looks dead: no progress at all
        assert drive(tmp_path, "blocking", "resume")["error"] == "ThreadBusy"
        assert drive(tmp_path, "blocking", "start")["error"] == "ThreadBusy"
        os.kill(holder.pid, signal.SIGCONT)
        (tmp_path / "release").touch()
        out, err = holder.communicate(timeout=60)
    finally:
        holder.kill()
    assert json.loads(out.splitlines()[-1])["status"]["result"]["status"] == "done", err
    assert entries(tmp_path) == [f"enter {holder.pid}", f"exit {holder.pid}"]
    assert drive(tmp_path, "blocking", "resume")["error"] == "RuntimeError"


@pytest.mark.crash
def test_a_killed_process_frees_the_thread_for_a_replay(tmp_path):
    holder = spawn(tmp_path, "start")
    try:
        wait_for(lambda: entries(tmp_path))
        assert drive(tmp_path, "blocking", "resume")["error"] == "ThreadBusy"
    finally:
        holder.kill()
        holder.wait(timeout=60)
    (tmp_path / "release").touch()
    done = drive(tmp_path, "blocking", "resume")
    assert done["status"]["result"]["status"] == "done"
    replay = [e for e in entries(tmp_path) if not e.endswith(str(holder.pid))]
    assert entries(tmp_path)[0] == f"enter {holder.pid}"
    assert (
        len(replay) == 2
        and replay[0].startswith("enter")
        and replay[1].startswith("exit")
    )
