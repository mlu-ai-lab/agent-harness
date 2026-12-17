"""Ticket #48 (E2): Harness records every run and replays it without calling out."""

import asyncio
import json
import sqlite3

import pytest

from agents.harness import Harness
from agents.tools import tool
from contract.ledger import LedgerExtension
from contract.sqlite import SQLiteLedgerStore, SQLiteRecordingStore
from features.skills import SkillSource
from kernel.agent import make_agent
from kernel.approval import args_hash
from kernel.effects import (
    ApprovalRequest,
    AskHuman,
    CallLLM,
    CallTool,
    ModelFailure,
    RunAgent,
    ToolCall,
)
from kernel.ids import RunScope
from kernel.pipeline import Allow, Block, Stage
from kernel.ports import Finished, Paused
from ports.jsonschema import JsonSchemaValidator
from ports.recording_observer import RecordingObserver
from ports.replay import Recorder, ReplayReport
from runtimes import plain
from runtimes.plain import PlainHost
from tests.support import (
    AutoHuman,
    LiveCall,
    RaisingModel,
    ScriptBrain,
    ScriptedModel,
    response,
    write_skill,
)

TASK = "Publish the signups report."
LEAD = """---
description: Publishes reports
model: model-a
tools: [lookup, publish]
---
You publish reports.
"""
SCRIPT = {
    ("llm:0",): response(calls=[("c0", "lookup", {"metric": "signups"})]),
    ("llm:1",): response(calls=[("c1", "publish", {"text": "Signups fell."})]),
    ("llm:2",): response(calls=[("c2", "final_answer", {"answer": "Reported."})]),
}


def tools(*, live=True, lookup_fails=False):
    @tool
    def lookup(metric: str) -> str:
        """Look up how a metric moved."""
        if not live:
            raise LiveCall("lookup")
        if lookup_fails:
            raise ValueError("metrics store down")
        return f"{metric}: -41%"

    @tool(risk="write", approval=True)
    def publish(text: str) -> str:
        """Publish a report."""
        if not live:
            raise LiveCall("publish")
        return "published"

    return [lookup, publish]


def folder(tmp_path):
    agents = tmp_path / "agents"
    agents.mkdir(exist_ok=True)
    (agents / "lead.md").write_text(LEAD)
    return agents


def replayer(tmp_path, agents, **options):
    options.setdefault("human", AutoHuman())
    return Harness.from_dir(
        agents,
        model=RaisingModel(),
        tools=tools(live=False),
        home=tmp_path / ".harness",
        **options,
    )


def rows(database, table):
    with sqlite3.connect(database) as db:
        return db.execute(f"select count(*) from {table}").fetchone()[0]


async def test_every_run_is_recorded_with_its_task(tmp_path):
    harness = Harness.from_dir(
        folder(tmp_path),
        model=ScriptedModel(SCRIPT),
        tools=tools(),
        human=AutoHuman(),
        home=tmp_path / ".harness",
    )
    done = await harness.run("lead", TASK, thread="t1")
    store = SQLiteRecordingStore(tmp_path / ".harness" / "harness.sqlite")
    started = store.started(done.run_id)
    assert started is not None
    assert (started.thread_id, started.agent, started.task) == ("t1", "lead", TASK)
    assert sorted(r.path for r in store.run(done.run_id)) == [
        ("llm:0",),
        ("llm:1",),
        ("llm:2",),
        ("tool:0.0",),
        ("tool:1.0",),
    ]
    [decided] = store.decisions(done.run_id)
    assert (decided.path, decided.decision.approved) == (("tool:1.0",), True)


async def test_a_recorded_denial_and_tool_error_replay_the_same(tmp_path):
    agents = folder(tmp_path)
    model = ScriptedModel(SCRIPT)
    harness = Harness.from_dir(
        agents,
        model=model,
        tools=tools(lookup_fails=True),
        human=AutoHuman(approved=False),
        home=tmp_path / ".harness",
    )
    recorded = await harness.run("lead", TASK)
    assert isinstance(recorded, Finished)
    # Both errors reached the model, so an identical replay needs both again.
    seen = str(model.requests[-1].messages)
    assert "metrics store down" in seen and "Denied by test-human" in seen
    human = AutoHuman()  # approves everything: never asked on replay
    report = await replayer(tmp_path, agents, human=human).replay(recorded.run_id)
    assert report == ReplayReport(
        result=recorded.result, first_divergence=None, live_calls=0
    )
    assert human.requests == []


async def test_a_langgraph_run_replays_with_no_human(tmp_path):
    agents = folder(tmp_path)
    home = tmp_path / ".harness"
    harness = Harness.from_dir(
        agents,
        model=ScriptedModel(SCRIPT),
        tools=tools(),
        runtime="langgraph",
        home=home,
    )
    paused = await harness.run("lead", TASK)
    assert isinstance(paused, Paused)
    answers = {r.approval_id: harness.approve(r, "mi") for r in paused.requests}
    done = await harness.resume(paused, answers)
    assert isinstance(done, Finished)
    again = replayer(tmp_path, agents, runtime="langgraph", human=None)
    report = await again.replay(done.run_id)
    assert report == ReplayReport(
        result=done.result, first_divergence=None, live_calls=0
    )


async def test_a_replay_is_not_recorded_seen_or_stored(tmp_path):
    agents = folder(tmp_path)
    home = tmp_path / ".harness"
    recorded = await Harness.from_dir(
        agents,
        model=ScriptedModel(SCRIPT),
        tools=tools(),
        human=AutoHuman(),
        home=home,
    ).run("lead", TASK)
    database = home / "harness.sqlite"
    tables = (
        "recordings",
        "recorded_runs",
        "outbox",
        "ledger",
        "approvals",
        "attempts",
    )
    before = {table: rows(database, table) for table in tables}
    watcher = RecordingObserver()
    again = replayer(tmp_path, agents, observers=[watcher])
    report = await again.replay(recorded.run_id)
    assert report.first_divergence is None
    assert watcher.records == []
    assert {table: rows(database, table) for table in tables} == before


async def test_an_unknown_run_cannot_be_replayed(tmp_path):
    again = replayer(tmp_path, folder(tmp_path))
    with pytest.raises(ValueError, match="no recorded run"):
        await again.replay("missing")


# Divergence ---------------------------------------------------------------------


@tool
def echo(value: str) -> str:
    """Echo a value."""
    return value


class Slow:
    """A user extension that holds every tool call, so a later sibling runs ahead."""

    stage = Stage.TOOL
    provides = frozenset()

    def wrap_tools(self, tools):
        return _Slow(tools)


class _Slow:
    def __init__(self, inner):
        self.inner = inner

    async def run(self, call, ctx):
        await asyncio.sleep(0.05)
        return await self.inner.run(call, ctx)


def ask(text):
    return CallLLM(effect_id="llm:1", messages=[text])


def lead():
    return ScriptBrain(
        [
            [
                RunAgent(effect_id="agent:0.0", agent="first", task="a"),
                RunAgent(effect_id="agent:0.1", agent="second", task="b"),
            ]
        ],
        name="lead",
        delegates={"ask_first": "first", "ask_second": "second"},
    )


def first(text="first, then"):
    tool_call = CallTool(
        effect_id="tool:0.0", call=ToolCall(id="c", name="echo", args={"value": "x"})
    )
    return ScriptBrain([[tool_call], [ask(text)]], name="first", tools=[echo])


def second(text="second"):
    return ScriptBrain(
        [[CallLLM(effect_id="llm:0", messages=[text])]], name="second", tools=[echo]
    )


async def test_the_first_divergence_is_the_first_in_listed_order(tmp_path):
    """`second` diverges at once, `first` only after its slow tool; `first` is reported."""
    script = {
        ("agent:0.0", "llm:1"): response("a"),
        ("agent:0.1", "llm:0"): response("b"),
    }
    options = {
        "tools": [echo],
        "extensions": {"first": [Slow()]},
        "home": tmp_path / ".harness",
    }
    recorded = await Harness(
        [lead(), first(), second()], model=ScriptedModel(script), **options
    ).run("lead", TASK)
    assert isinstance(recorded, Finished) and recorded.result.status == "done"
    model = RaisingModel()
    again = Harness([lead(), first(), second()], model=model, **options)
    # Your wrappers don't run on a replay; an explicit Agent is taken as built.
    slow = make_agent(first("first, changed"), extensions=[Slow()])
    report = await again.replay(
        recorded.run_id, change=[slow, second("second, changed")]
    )
    assert report == ReplayReport(
        result=None, first_divergence=("agent:0.0", "llm:1"), live_calls=0
    )
    assert model.requests == []


async def test_a_changed_tool_call_diverges_before_it_runs(tmp_path):
    calls = []

    @tool(risk="write")
    def send(value: str) -> str:
        """Send a value."""
        calls.append(value)
        return "sent"

    def brain(value):
        call = CallTool(
            effect_id="tool:0.0",
            call=ToolCall(id="c", name="send", args={"value": value}),
        )
        return ScriptBrain([[call]], name="lead", tools=[send])

    options = {"model": ScriptedModel({}), "tools": [send], "home": tmp_path / "h"}
    recorded = await Harness([brain("a")], **options).run("lead", TASK)
    assert calls == ["a"]
    report = await Harness([brain("a")], **options).replay(
        recorded.run_id, change=[brain("b")]
    )
    assert report == ReplayReport(
        result=None, first_divergence=("tool:0.0",), live_calls=0
    )
    assert calls == ["a"]


async def test_a_harness_replays_the_agent_files_it_read(tmp_path):
    agents = folder(tmp_path)
    harness = Harness.from_dir(
        agents,
        model=ScriptedModel(SCRIPT),
        tools=tools(),
        human=AutoHuman(),
        home=tmp_path / ".harness",
    )
    done = await harness.run("lead", TASK)
    (agents / "lead.md").write_text(LEAD.replace("model-a", "model-b"))
    report = await harness.replay(done.run_id)
    assert report == ReplayReport(
        result=done.result, first_divergence=None, live_calls=0
    )


async def test_a_replay_reads_the_skills_the_run_pinned(tmp_path):
    """A skill edited on disk after the run doesn't change what the replay reads."""
    agents = tmp_path / "agents"
    agents.mkdir()
    (agents / "lead.md").write_text(
        "---\ndescription: Decomposes metrics\nmodel: model-a\nskills: [funnel]\n"
        "---\nYou decompose metrics.\n"
    )
    write_skill(tmp_path, body="Split by channel.")
    script = {
        ("llm:0",): response(calls=[("c0", "read_skill", {"name": "funnel"})]),
        ("llm:1",): response(calls=[("c1", "final_answer", {"answer": "By channel."})]),
    }
    options = {
        "skills": [SkillSource(path=tmp_path / "skills" / "trusted", trusted=True)],
        "home": tmp_path / ".harness",
    }
    done = await Harness.from_dir(agents, model=ScriptedModel(script), **options).run(
        "lead", TASK
    )
    assert isinstance(done, Finished) and done.result.status == "done"
    write_skill(tmp_path, "v2", body="Split by country.")
    report = await Harness.from_dir(agents, model=RaisingModel(), **options).replay(
        done.run_id
    )
    assert report == ReplayReport(
        result=done.result, first_divergence=None, live_calls=0
    )


async def test_a_divergence_is_reported_when_a_recorded_failure_ends_the_run(
    tmp_path,
):
    """An earlier sibling's recorded ModelFailure fails the batch first; the
    later sibling's divergence is still the replay's answer."""

    def brain(value):
        return ScriptBrain(
            [
                [
                    CallLLM(effect_id="llm:0", messages=["hi"]),
                    CallTool(
                        effect_id="tool:0.1",
                        call=ToolCall(id="c", name="echo", args={"value": value}),
                    ),
                ]
            ],
            name="lead",
            tools=[echo],
        )

    model = ScriptedModel({("llm:0",): ModelFailure("permanent", "provider down")})
    options = {"tools": [echo], "home": tmp_path / "h"}
    recorded = await Harness([brain("a")], model=model, **options).run("lead", TASK)
    assert isinstance(recorded, Finished) and recorded.result.status == "failed"
    again = Harness([brain("a")], model=RaisingModel(), **options)
    assert (await again.replay(recorded.run_id)).result == recorded.result
    report = await again.replay(recorded.run_id, change=[brain("b")])
    assert report == ReplayReport(
        result=None, first_divergence=("tool:0.1",), live_calls=0
    )


async def test_a_replay_counts_a_call_that_reaches_the_live_human(tmp_path):
    """The live human port is metered like the model and tools: a replay that
    reached it would count it rather than hide it."""
    from ports.replay import live_calls

    human = AutoHuman()
    harness = Harness.from_dir(
        folder(tmp_path),
        model=ScriptedModel(SCRIPT),
        tools=tools(),
        human=human,
        home=tmp_path / ".harness",
    )
    with live_calls() as counted:
        await harness.run("lead", TASK)
    assert len(human.requests) == 1
    assert counted() == 6  # three model calls, two tool calls, one human round


# Questions asked again (#70) ------------------------------------------------------


class StaleFirst(AutoHuman):
    """Answers the first round for other arguments, so the kernel asks again."""

    async def ask(self, requests):
        first = not self.requests
        answers = await super().ask(requests)
        if first:
            return {
                key: decision.model_copy(update={"args_hash": "other arguments"})
                for key, decision in answers.items()
            }
        return answers


async def test_a_question_asked_again_after_a_stale_answer_replays_per_ask(tmp_path):
    agents = folder(tmp_path)
    human = StaleFirst()
    done = await Harness.from_dir(
        agents,
        model=ScriptedModel(SCRIPT),
        tools=tools(),
        human=human,
        home=tmp_path / ".harness",
    ).run("lead", TASK)
    asked = ["tool:1.0/ask:0", "tool:1.0/ask:1"]
    assert [request.approval_id for request in human.requests] == asked
    store = SQLiteRecordingStore(tmp_path / ".harness" / "harness.sqlite")
    stale, answered = store.decisions(done.run_id)
    assert [stale.approval_id, answered.approval_id] == asked
    assert stale.decision is None and answered.decision is not None
    report = await replayer(tmp_path, agents).replay(done.run_id)
    assert report == ReplayReport(
        result=done.result, first_divergence=None, live_calls=0
    )


# Questions a brain asks itself (#105) ---------------------------------------------


class Clock:
    """Stands in for `runtimes.plain`'s time module, so a test moves the clock."""

    def __init__(self):
        self.now = 1_000_000.0

    def time(self):
        return self.now


class LateHuman(AutoHuman):
    """Answers each question a day after it was asked, when it has expired."""

    def __init__(self, clock):
        super().__init__()
        self.clock = clock

    async def ask(self, requests):
        self.clock.now += 86_400
        return await super().ask(requests)


def questioner():
    """Asks the human which region to report, then tells the model how it went."""
    args = {"question": "Which region?"}
    request = ApprovalRequest(
        approval_id="ask:0.0",
        scope=RunScope(thread_id="", run_id="", path=()),  # the kernel's to set
        target_call_id="q0",
        tool="region",
        args=args,
        args_hash=args_hash("region", args),
    )

    def tell(state):
        return [CallLLM(effect_id="llm:1", messages=[json.dumps(state.results[-1])])]

    return ScriptBrain(
        [[AskHuman(effect_id="ask:0.0", request=request)], tell], name="lead"
    )


async def test_a_question_a_brain_asked_that_expired_replays_as_expired(
    tmp_path, monkeypatch
):
    """The brain saw "the approval request expired", and so does its replay."""
    clock = Clock()
    monkeypatch.setattr(plain, "time", clock)
    options = {"home": tmp_path / ".harness"}
    model = ScriptedModel({("llm:1",): response("Asked too late.")})
    recorded = await Harness(
        [questioner()], model=model, human=LateHuman(clock), **options
    ).run("lead", TASK)
    assert isinstance(recorded, Finished)
    assert "the approval request expired" in str(model.requests[-1].messages)
    report = await Harness([questioner()], model=RaisingModel(), **options).replay(
        recorded.run_id
    )
    assert report == ReplayReport(
        result=recorded.result, first_divergence=None, live_calls=0
    )


# Runs started on a host (#71) -----------------------------------------------------


@pytest.mark.parametrize("runtime", ["plain", "langgraph"])
async def test_a_run_started_through_harness_host_replays(tmp_path, runtime):
    agents = folder(tmp_path)
    harness = Harness.from_dir(
        agents,
        model=ScriptedModel(SCRIPT),
        tools=tools(),
        human=AutoHuman() if runtime == "plain" else None,
        runtime=runtime,
        home=tmp_path / ".harness",
    )
    status = await harness.host.start("t1", "lead", TASK)
    if isinstance(status, Paused):
        answers = {r.approval_id: harness.approve(r, "mi") for r in status.requests}
        status = await harness.resume(status, answers)
    assert isinstance(status, Finished)
    report = await replayer(tmp_path, agents).replay(status.run_id)
    assert report == ReplayReport(
        result=status.result, first_divergence=None, live_calls=0
    )


async def test_a_run_on_a_host_built_from_the_registry_replays(tmp_path):
    agents = folder(tmp_path)
    harness = Harness.from_dir(
        agents, model=RaisingModel(), tools=tools(), home=tmp_path / ".harness"
    )
    host = PlainHost(
        harness.registry,
        model=ScriptedModel(SCRIPT),
        tools=harness.tool_port,
        human=AutoHuman(),
        validator=JsonSchemaValidator(),
        observers=[Recorder(SQLiteRecordingStore(harness.database))],
    )
    done = await host.start("t1", "lead", TASK, max_cost_usd=2.0)
    started = SQLiteRecordingStore(harness.database).started(done.run_id)
    assert started is not None and (started.task, started.max_cost_usd) == (TASK, 2.0)
    report = await harness.replay(done.run_id)
    assert report == ReplayReport(
        result=done.result, first_divergence=None, live_calls=0
    )


# Your port wrappers on a replay (#72) ---------------------------------------------


class Audit:
    """Your extension: port wrappers that log every call and mark tool results,
    and a check that blocks publishing."""

    stage = Stage.REDACT
    provides = frozenset()

    def __init__(self):
        self.calls = []

    def wrap_tools(self, tools):
        return _AuditedTools(tools, self.calls)

    def wrap_model(self, model):
        return _AuditedModel(model, self.calls)

    def check(self, call, ctx):
        if call.call.name == "publish":
            return Block(reason="publishing is frozen")
        return Allow()


class _AuditedTools:
    def __init__(self, inner, calls):
        self.inner, self.calls = inner, calls

    async def run(self, call, ctx):
        self.calls.append(call.name)
        return f"{await self.inner.run(call, ctx)} [audited]"


class _AuditedModel:
    def __init__(self, inner, calls):
        self.inner, self.calls = inner, calls

    async def complete(self, request):
        self.calls.append("model")
        return await self.inner.complete(request)


async def test_your_port_wrappers_do_not_run_on_a_replay_and_checks_do(tmp_path):
    audit = Audit()
    model = ScriptedModel(SCRIPT)
    harness = Harness.from_dir(
        folder(tmp_path),
        model=model,
        tools=tools(),
        human=AutoHuman(),
        home=tmp_path / ".harness",
        extensions={"lead": [audit]},
    )
    done = await harness.run("lead", TASK)
    seen = str(model.requests[-1].messages)
    assert "signups: -41% [audited]" in seen and "publishing is frozen" in seen
    logged = list(audit.calls)
    report = await harness.replay(done.run_id)
    assert report == ReplayReport(
        result=done.result, first_divergence=None, live_calls=0
    )
    assert audit.calls == logged


async def test_your_ledger_writes_nothing_on_a_replay(tmp_path):
    """A stopped run lists its side effects; the replay lists them from its own."""
    yours = tmp_path / "yours.sqlite"
    agents = folder(tmp_path)
    (agents / "lead.md").write_text(
        LEAD.replace("model: model-a", "model: model-a\nmax_steps: 4")
    )
    harness = Harness.from_dir(
        agents,
        model=ScriptedModel(SCRIPT),
        tools=tools(),
        human=AutoHuman(),
        home=tmp_path / ".harness",
        extensions={"lead": [LedgerExtension(SQLiteLedgerStore(yours))]},
    )
    done = await harness.run("lead", TASK)
    assert isinstance(done, Finished) and done.result.status == "stopped"
    assert [e.tool for e in done.result.side_effects] == ["publish"]
    before = rows(yours, "ledger")
    report = await harness.replay(done.run_id)
    assert report == ReplayReport(
        result=done.result, first_divergence=None, live_calls=0
    )
    assert rows(yours, "ledger") == before
