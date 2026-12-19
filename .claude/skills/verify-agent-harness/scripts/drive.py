"""One journey variant in one fresh process, through the harness's public API.

Run by verify.py as:
    uv run --no-sync python .claude/skills/verify-agent-harness/scripts/drive.py <journey> <variant> <scratch-dir> [step]
with the repo root as cwd and on PYTHONPATH. Prints one JSON object on its last stdout line.
A public component that is still a T0 stub prints {"stub": "NotImplementedError", ...},
the same convention as tests/scenario.py.

Only external systems are faked (model, tools, human), through the ports the harness
already defines; the doubles come from the repo's own test kit (tests/support.py).
"""

import asyncio
import json
import os
import sys
import tempfile
import traceback
from pathlib import Path

from kernel.agent import FailClosed, Registry, make_agent
from kernel.effects import (
    ApprovalRequest,
    AskHuman,
    CallLLM,
    Done,
    ModelFailure,
    ToolFailure,
    ToolSpec,
)
from kernel.ids import RunScope, idempotency_key
from runtimes.plain import PlainHost
from tests.support import (
    AutoHuman,
    ExecutionLog,
    FakeService,
    ScriptBrain,
    ScriptedModel,
    Tools,
    call,
    crash_at,
    response,
    text,
)

THREAD = "verify"


def plain_host(
    brain, *, model=None, tools=None, human=None, max_steps=50, validator=None
):
    agent = make_agent(brain, max_steps=max_steps)
    return PlainHost(
        Registry(agents={brain.name: agent}, run_step_budget=500),
        model=model or ScriptedModel({}),
        tools=tools or Tools(),
        human=human,
        validator=validator,
    )


def finished(outcome):
    return outcome.model_dump(mode="json")


# ---- run-a-task -------------------------------------------------------------


class AnswerBrain(ScriptBrain):
    """Two model turns, then answers with what the model said."""

    def decide(self, state):
        if state.turn == len(self.batches):
            return [Done(answer=[text(r["value"]["message"]) for r in state.results])]
        return super().decide(state)


async def loop(variant, scratch):
    log = ExecutionLog(scratch / "executions.log")
    brain = AnswerBrain(
        [
            [CallLLM(effect_id="llm:0", messages=[{"role": "user", "content": "hi"}])],
            [CallLLM(effect_id="llm:1", messages=[])],
        ],
        name="assistant",
    )
    script = {("llm:0",): response("first"), ("llm:1",): response("second")}
    max_steps = 50
    if variant == "budget":
        max_steps = 1
    if variant == "model-failure":
        script[("llm:0",)] = ModelFailure("permanent", "provider down")
    model = ScriptedModel(script, log)
    host = plain_host(brain, model=model, max_steps=max_steps)
    outcome = await host.start(THREAD, "assistant", "say two things")
    return {
        "status": finished(outcome),
        "model_paths": [list(r.path) for r in model.requests],
        "executions": dict(log.counts()),
    }


# ---- human-input ------------------------------------------------------------


class HumanBrain(ScriptBrain):
    def decide(self, state):
        if state.turn == 1:
            return [Done(answer=state.results[0]["value"])]
        return super().decide(state)


async def human(variant, scratch):
    request = ApprovalRequest(
        approval_id="approval-1",
        scope=RunScope(thread_id=THREAD, run_id="r", path=()),
        target_call_id="question",
        tool="question",
        args={"text": "Ship it?"},
        args_hash="0" * 64,
    )
    brain = HumanBrain([[AskHuman(effect_id="ask:0", request=request)]], name="asker")
    person = AutoHuman(approved=variant != "deny")
    host = plain_host(brain, human=person)
    outcome = await host.start(THREAD, "asker", "ask the human")
    try:
        await host.resume(THREAD, {})
        resume = "returned"
    except RuntimeError as error:
        resume = "RuntimeError: " + str(error)
    return {
        "status": finished(outcome),
        "asked": [r.approval_id for r in person.requests],
        "resume": resume,
    }


# ---- tool-calls -------------------------------------------------------------


LOOKUP = ToolSpec(
    name="lookup",
    description="Look up a metric",
    input_schema={
        "type": "object",
        "properties": {"q": {"type": "string"}},
        "required": ["q"],
        "additionalProperties": False,
    },
)
BROKEN = ToolSpec(
    name="broken", description="Always fails", input_schema={"type": "object"}
)
BLOB = ToolSpec(
    name="blob", description="Returns a non-JSON value", input_schema={"type": "object"}
)


class FakeTools:
    """External tool system behind ToolPort; logs every call that reaches it."""

    def __init__(self, log):
        self.log = log

    async def run(self, call, ctx):
        self.log.append(
            json.dumps(
                {
                    "tool": call.name,
                    "args": call.args,
                    "path": list(ctx.scope.path),
                    "key_len": len(ctx.idempotency_key),
                    "attempt": ctx.attempt,
                }
            )
        )
        if call.name == "broken":
            raise ToolFailure("permanent", "upstream 500")
        if call.name == "blob":
            return object()
        return {"q": call.args["q"], "rows": 3}


class ResultsBrain(ScriptBrain):
    def decide(self, state):
        if state.turn == len(self.batches):
            return [Done(answer=state.results)]
        return super().decide(state)


async def tools(variant, scratch):
    from ports.jsonschema import JsonSchemaValidator

    log = ExecutionLog(scratch / "tool-calls.jsonl")
    if variant == "strikes":
        batches = [
            [call("lookup", effect_id=f"tool:{n}.0", args={"q": 5}, call_id="call_0")]
            for n in range(3)
        ]
    else:
        batches = [
            [
                call(
                    "lookup",
                    effect_id="tool:0.0",
                    args={"q": "signups"},
                    call_id="call_0",
                ),
                call("drop_table", effect_id="tool:0.1", args={}, call_id="call_1"),
                call("lookup", effect_id="tool:0.2", args={"q": 5}, call_id="call_2"),
                call("broken", effect_id="tool:0.3", args={}, call_id="call_3"),
                call("blob", effect_id="tool:0.4", args={}, call_id="call_4"),
            ]
        ]
    brain = ResultsBrain(batches, name="worker", tools=[LOOKUP, BROKEN, BLOB])
    host = plain_host(brain, tools=FakeTools(log), validator=JsonSchemaValidator())
    outcome = await host.start(THREAD, "worker", "use tools")
    reached = (
        [json.loads(line) for line in log.path.read_text().splitlines()]
        if log.path.exists()
        else []
    )
    return {"status": finished(outcome), "reached_tool_layer": reached}


# ---- fail-closed ------------------------------------------------------------


def tool(name, **options):
    return ToolSpec(
        name=name, description=name, input_schema={"type": "object"}, **options
    )


async def fail_closed(variant, scratch):
    if variant == "registry":
        from kernel.agent import DelegationError, build_registry

        a = make_agent(ScriptBrain(name="a", delegates={"to_b": "b"}))
        b = make_agent(ScriptBrain(name="b", delegates={"to_a": "a"}))
        lone = make_agent(ScriptBrain(name="lone", delegates={"to_ghost": "ghost"}))
        out = {}
        for label, agents in {"cycle": [a, b], "missing": [lone]}.items():
            try:
                build_registry(agents)
                out[label] = "built"
            except DelegationError as error:
                out[label] = "DelegationError: " + str(error)
        return {"registry": out}
    cases = {
        "write_no_ledger": [tool("send", risk="write")],
        "irreversible_no_ledger": [tool("pay", risk="irreversible")],
        "approval_no_approvals": [tool("ask", requires_approval=True)],
        "read_only": [tool("lookup")],
    }
    out = {}
    for label, specs in cases.items():
        try:
            make_agent(ScriptBrain(name=label, tools=specs))
            out[label] = "built"
        except FailClosed as error:
            out[label] = "FailClosed: " + str(error)
    return {"make_agent": out}


# ---- ledger -----------------------------------------------------------------


class CampaignTools:
    """The external campaign API behind ToolPort; logs every call that reaches it."""

    def __init__(self, scratch):
        self.service = FakeService(scratch / "service.sqlite")
        self.log = ExecutionLog(scratch / "tool-calls.jsonl")

    async def run(self, call, ctx):
        self.log.append(
            json.dumps({"key": ctx.idempotency_key, "attempt": ctx.attempt})
        )
        result = self.service.commit(ctx.idempotency_key, call.args["campaign"])
        crash_at("ledger.after_commit")
        return result


async def ledger(variant, scratch, step):
    """One entry into a write tool's durable step; `run` first, then `resume`.

    Plays the durable runtime until LangGraphHost (#8) lands: the run id is saved
    before any effect and read back on resume, the step counts its attempt first,
    and the tool runs in `ToolStep`, the step body every host calls (ADR 0009).
    """
    from contract.ledger import LedgerExtension
    from contract.sqlite import SQLiteAttemptStore, SQLiteLedgerStore
    from kernel.steps import ToolStep

    risk, idempotent = {
        "irreversible": ("irreversible", False),
        "idempotent": ("write", True),
    }[variant]
    pause = tool("pause_campaign", risk=risk, idempotent=idempotent)
    effect = call("pause_campaign", args={"campaign": "spring_promo"})
    database = scratch / "harness.sqlite"
    store = SQLiteLedgerStore(database)
    agent = make_agent(
        ScriptBrain([[effect]], name="fixer", tools=[pause]),
        extensions=[LedgerExtension(store)],
    )
    run_file = scratch / "run.json"
    if step == "run":
        run_file.write_text(json.dumps({"run_id": "run-1"}))
    run_id = json.loads(run_file.read_text())["run_id"]
    scope = RunScope(thread_id=THREAD, run_id=run_id, path=("tool:0.0",))
    attempt = SQLiteAttemptStore(database).increment(scope)
    result = await ToolStep(CampaignTools(scratch), agent.extensions).run(
        effect, scope, pause, attempt
    )
    entry = store.get(idempotency_key(scope))
    return {
        "result": result.model_dump(mode="json"),
        "attempt": attempt,
        "key": idempotency_key(scope),
        "ledger": None if entry is None else entry.model_dump(mode="json"),
    }


# ---- subagents ----------------------------------------------------------------


class SiblingTools(Tools):
    """The first-listed child's call waits until the second child's call has run."""

    def __init__(self):
        super().__init__()
        self.order, self.second_ran = [], asyncio.Event()

    async def run(self, call, ctx):
        if ctx.scope.path[0] == "agent:0.0":
            await self.second_ran.wait()
        self.calls.append((call, ctx))
        self.order.append(list(ctx.scope.path))
        if ctx.scope.path[0] == "agent:0.1":
            self.second_ran.set()
        return "result from " + ctx.scope.path[0]


class Echo(ScriptBrain):
    """Finishes with its last result's value: a child's tool text, or each child's answer."""

    def __init__(self, batches, **options):
        super().__init__(batches, **options)
        self.width = len(batches[-1])  # how many results the last batch folded

    def decide(self, state):
        if state.turn < len(self.batches):
            return self.batches[state.turn]
        last = [r["value"] for r in state.results[-self.width :]]
        answers = [v["answer"] if isinstance(v, dict) else v for v in last]
        return [Done(answer=answers if len(answers) > 1 else answers[0])]


class LoggedTools:
    """Logs each tool step. The analyst's first call waits until the checker is done.

    So the original run registers the checker's second call before the analyst's,
    and a replay registers them the other way round: a host that matched saved
    results by call order alone would hand the analyst the checker's result.
    """

    def __init__(self, log):
        self.log = log

    async def run(self, call, ctx):
        where = "/".join(ctx.scope.path)
        if where == "agent:0.0/tool:0.0":
            while "tool agent:0.1/tool:1.0" not in self.log.counts():
                await asyncio.sleep(0.02)
            await asyncio.sleep(0.3)  # the checker's task returns and is saved
        self.log.append("tool " + where)
        if where == "agent:0.0/tool:1.0":
            crash_at("subagents.analyst.tool:1.0")
        return "result from " + where


async def subagents_crash(scratch, step):
    """Two parallel children on LangGraphHost; a kill inside the analyst's second step."""
    from contract.sqlite import SQLiteAttemptStore
    from kernel.agent import build_registry
    from kernel.effects import RunAgent
    from ports.jsonschema import JsonSchemaValidator
    from runtimes.langgraph import LangGraphHost

    names = ("analyst", "checker")
    parent = Echo(
        [
            [
                RunAgent(effect_id=f"agent:0.{i}", agent=n, task=n)
                for i, n in enumerate(names)
            ]
        ],
        name="investigator",
        delegates={n: n for n in names},
    )
    children = [
        Echo(
            [[call("lookup")], [call("lookup", effect_id="tool:1.0")]],
            name=name,
            tools=[tool("lookup")],
        )
        for name in names
    ]
    db = scratch / "harness.sqlite"
    host = LangGraphHost(
        build_registry(
            [make_agent(b) for b in (parent, *children)], run_step_budget=20
        ),
        model=ScriptedModel({}),
        tools=LoggedTools(ExecutionLog(scratch / "executions.log")),
        validator=JsonSchemaValidator(),
        attempts=SQLiteAttemptStore(db),
        database=db,
    )
    try:
        if step == "start":
            outcome = await host.start(THREAD, "investigator", "the parent's own task")
        else:
            outcome = await host.resume(THREAD, {})
    except RuntimeError as error:
        return {"error": type(error).__name__, "message": str(error)}
    return {"status": finished(outcome)}


async def subagents(variant, scratch, step="start"):
    """A parent fans out to sub-agents through build_registry and PlainHost (K4)."""
    from contract.ledger import LedgerExtension
    from contract.sqlite import SQLiteLedgerStore
    from kernel.agent import build_registry
    from kernel.effects import RunAgent
    from ports.jsonschema import JsonSchemaValidator

    def delegate(effect_id, agent, task):
        return RunAgent(effect_id=effect_id, agent=agent, task=task)

    if variant == "crash":
        return await subagents_crash(scratch, step)
    if variant == "parallel":
        parent = ScriptBrain(
            [
                [
                    delegate("agent:0.0", "analyst", "analyse"),
                    delegate("agent:0.1", "checker", "check"),
                ]
            ],
            name="investigator",
            delegates={"a": "analyst", "c": "checker"},
        )
        children = [
            ScriptBrain(
                [[call("lookup")]], name=name, tools=[tool("lookup")], finish=name
            )
            for name in ("analyst", "checker")
        ]
        tools, extensions = SiblingTools(), []
    else:
        parent = ScriptBrain(
            [[delegate("agent:0.0", "fixer", "pause spring_promo")]],
            name="investigator",
            delegates={"f": "fixer"},
        )
        children = [
            ScriptBrain(
                [
                    [call("pause_campaign")],
                    [call("pause_campaign", effect_id="tool:1.0")],
                ],
                name="fixer",
                tools=[tool("pause_campaign", risk="irreversible")],
            )
        ]
        tools = Tools("paused")
        extensions = [LedgerExtension(SQLiteLedgerStore(scratch / "harness.sqlite"))]
    agents = [make_agent(parent)] + [
        # The stopped variant's fixer has one step for its two batches.
        make_agent(
            c, max_steps=2 if variant == "parallel" else 1, extensions=extensions
        )
        for c in children
    ]
    host = PlainHost(
        build_registry(agents, run_step_budget=20),
        model=ScriptedModel({}),
        tools=tools,
        validator=JsonSchemaValidator(),
    )
    outcome = await host.start(THREAD, "investigator", "the parent's own task")
    return {
        "status": finished(outcome),
        "parent_folded": [
            [r.model_dump(mode="json") for r in results] for results in parent.folded
        ],
        "child_tasks": {c.name: [task for task, _ in c.started] for c in children},
        "tool_paths": [list(ctx.scope.path) for _, ctx in tools.calls],
        "finish_order": getattr(tools, "order", []),
    }


# ---- simple path (#33) -------------------------------------------------------


async def simple_path(variant, scratch):
    """examples/counter through Harness.from_dir: a Python and a markdown counter."""
    from agents.harness import Harness
    from examples.counter.demo import (
        AGENTS,
        RuleCounter,
        ScriptedModel,
        count_words,
        run,
    )

    runs = {}
    for label, counter in (("RuleCounter", RuleCounter()), ("counter.md", None)):
        answer, paths = await run(counter, variant, scratch)
        runs[label] = {"answer": answer, "paths": paths}
    harness = Harness.from_dir(
        AGENTS,
        model=ScriptedModel(),
        tools=[count_words],
        runtime=variant,
        home=scratch,
    )
    return {"runs": runs, "explain": harness.explain()}


# ---- model port (#44) -------------------------------------------------------


async def model_port(variant, scratch):
    """examples/counter's lead and counter.md through PydanticAIModel over a
    FunctionModel: Msg <-> Pydantic AI conversion, usage and cost on every call."""
    from agents.harness import Harness
    from examples.counter.demo import AGENTS, TEXT, count_words
    from ports.model import PydanticAIModel
    from ports.recording_observer import RecordingObserver
    from tests.function_model import counter_model

    fn_model, script = counter_model(TEXT)
    observer = RecordingObserver()
    harness = Harness.from_dir(
        AGENTS,
        model=PydanticAIModel(fn_model),
        tools=[count_words],
        runtime=variant,
        home=scratch,
        observers=[observer],
    )
    status = await harness.run("lead", f"How many words in '{TEXT}'?")
    calls = [
        {
            "path": "/".join(r["ctx"]["path"]),
            "model": r["result"]["value"]["model"],
            "finish_reason": r["result"]["value"]["finish_reason"],
            "response_id": r["result"]["value"]["response_id"],
            "usage": r["usage"],
        }
        for r in observer.records
        if r["kind"] == "effect_finished" and r["effect"]["kind"] == "llm"
    ]
    return {
        "status": status.model_dump(mode="json"),
        "model_calls": calls,
        "signatures_sent_back": script.sent_back,
    }


# ---- record and replay (#48) -------------------------------------------------

REPLAY_LEAD = """---
description: Investigates a metric drop
model: model-a
tools: [lookup, publish]
delegates: [helper]
---
You investigate metric drops.
"""
REPLAY_HELPER = """---
description: Checks data quality
model: model-a
---
{prompt}
"""


async def replay(variant, scratch, step):
    """Record a run (`record`), then replay it in fresh processes (`replay`, `change`).

    The run has a tool call, a sub-agent and an approved write. `variant` is the
    runtime that records it; replays never call the model or a tool function:
    both raise, and every live tool call is logged to executions.log.
    """
    from agents.harness import Harness
    from agents.tools import tool
    from contract.sqlite import SQLiteRecordingStore
    from tests.support import LiveCall, RaisingModel

    log = ExecutionLog(scratch / "executions.log")
    live = step == "record"

    @tool
    def lookup(metric: str) -> str:
        """Look up how a metric moved."""
        if not live:
            raise LiveCall("lookup")
        log.append("tool lookup")
        return f"{metric}: -41% on paid search"

    @tool(risk="write", approval=True)
    def publish(text: str) -> str:
        """Publish a report."""
        if not live:
            raise LiveCall("publish")
        log.append("tool publish")
        return "published"

    agents = scratch / "agents"
    agents.mkdir(exist_ok=True)
    (agents / "lead.md").write_text(REPLAY_LEAD)
    (agents / "helper.md").write_text(
        REPLAY_HELPER.format(prompt="You check data quality.")
    )
    home = scratch / ".harness"
    run_file = scratch / "run.json"
    if live or step == "trial":
        script = {
            ("llm:0",): response(
                calls=[
                    ("call_0", "lookup", {"metric": "signups"}),
                    ("call_1", "ask_helper", {"task": "Check the signups data."}),
                ]
            ),
            ("agent:0.1", "llm:0"): response(
                calls=[("call_0", "final_answer", {"answer": "The data is clean."})]
            ),
            ("llm:1",): response(
                calls=[("call_0", "publish", {"text": "Signups fell on paid search."})]
            ),
            ("llm:2",): response(
                calls=[("call_0", "final_answer", {"answer": "Published."})]
            ),
        }
    if live:
        harness = Harness.from_dir(
            agents,
            model=ScriptedModel(script, log),
            tools=[lookup, publish],
            human=AutoHuman() if variant == "plain" else None,
            runtime=variant,
            home=home,
        )
        status = await harness.run("lead", "Why did signups drop?")
        if variant == "langgraph":
            answers = {
                r.approval_id: harness.approve(r, "verify") for r in status.requests
            }
            status = await harness.resume(status, answers)
        run_file.write_text(json.dumps({"run_id": status.run_id}))
        rows = SQLiteRecordingStore(harness.database).run(status.run_id)
        return {
            "status": status.model_dump(mode="json"),
            "recordings": sorted(["/".join(r.path), r.attempt, r.kind] for r in rows),
        }
    run_id = json.loads(run_file.read_text())["run_id"]
    if step == "trial":
        from agents.evals import run_trials
        from agents.evals.graders import ExactMatch
        from contract.evals import Case

        harness = Harness.from_dir(
            agents,
            model=ScriptedModel(script),
            tools=[lookup, publish],
            runtime=variant,
            home=home,
        )
        try:
            case = Case.from_recording(run_id, {"answer": "Published."})
            report = await run_trials(
                harness, [case], [ExactMatch()], agent="lead", trials=2
            )
            return report.model_dump(mode="json", exclude={"report"})
        finally:
            harness.close()
    change = []
    if step == "change":
        changed = scratch / "changed"
        changed.mkdir(exist_ok=True)
        (changed / "helper.md").write_text(
            REPLAY_HELPER.format(prompt="You audit data quality.")
        )
        change = [changed / "helper.md"]
    model = RaisingModel()
    harness = Harness.from_dir(
        agents,
        model=model,
        tools=[lookup, publish],
        human=AutoHuman() if variant == "plain" else None,
        runtime=variant,
        home=home,
    )
    report = await harness.replay(run_id, change=change)
    evidence = {
        "report": report.model_dump(mode="json"),
        "model_requests": len(model.requests),
    }
    if step == "replay":
        evidence["public_record"] = harness.record(run_id).model_dump(mode="json")
    return evidence


# ---- cost cap (#49) ----------------------------------------------------------

COST_LEAD = """---
description: Investigates a metric drop
tools: [note]
delegates: [helper]
max_cost_usd: 0.05
---
You investigate metric drops.
"""
COST_HELPER = """---
description: Checks data quality
tools: [note]
---
You check data quality.
"""


async def cost(variant, scratch, step):
    """A capped run (`run`), then its replay in a fresh process (`replay`) (K11).

    The lead's own cap is 0.05 and the run's 0.03, so 0.03 applies. Every model
    call costs 0.01: the lead's first call and its helper's two spend the cap, so
    the lead stops before its second call with both notes listed. The replay's
    model and tool raise on any call.
    """
    from agents.harness import Harness
    from agents.tools import tool
    from tests.support import LiveCall, RaisingModel

    log = ExecutionLog(scratch / "executions.log")
    live = step == "run"

    @tool(risk="write")
    def note(text: str) -> str:
        """Write a note."""
        if not live:
            raise LiveCall("note")
        log.append("tool note")
        return "noted"

    agents = scratch / "agents"
    agents.mkdir(exist_ok=True)
    (agents / "lead.md").write_text(COST_LEAD)
    (agents / "helper.md").write_text(COST_HELPER)
    home = scratch / ".harness"
    run_file = scratch / "run.json"
    if live:
        script = {
            ("llm:0",): response(
                calls=[
                    ("call_0", "note", {"text": "signups fell"}),
                    ("call_1", "ask_helper", {"task": "Check the signups data."}),
                ]
            ),
            ("agent:0.1", "llm:0"): response(
                calls=[("call_0", "note", {"text": "data is clean"})]
            ),
            ("agent:0.1", "llm:1"): response(
                calls=[("call_0", "final_answer", {"answer": "The data is clean."})]
            ),
            ("llm:1",): response(
                calls=[("call_0", "final_answer", {"answer": "over the cap"})]
            ),
        }
        model = ScriptedModel(script, log)
        harness = Harness.from_dir(
            agents, model=model, tools=[note], runtime=variant, home=home
        )
        status = await harness.run("lead", "Why did signups drop?", max_cost_usd=0.03)
        run_file.write_text(json.dumps({"run_id": status.run_id}))
        return {
            "status": status.model_dump(mode="json"),
            "model_paths": ["/".join(r.path) for r in model.requests],
        }
    model = RaisingModel()
    harness = Harness.from_dir(agents, model=model, tools=[note], home=home)
    report = await harness.replay(json.loads(run_file.read_text())["run_id"])
    return {
        "report": report.model_dump(mode="json"),
        "model_requests": len(model.requests),
    }


# ---- M1b: Postgres, the fence, tracing, credentials, MCP ----------------------

M1B_LEAD = """---
description: Publishes a report
tools: [fetch, publish]
---
You publish reports.
"""
M1B_TOKEN = "VERIFY_TOKEN"  # the secret `fetch` resolves (K6), set by verify.py
M1B_CONTEXT = {"user_id": "u-verify", "credentials": {"ref": "user:verify"}}


def m1b_database(variant, scratch):
    """The run's database: a fresh schema on TEST_DATABASE_URL's server for
    `postgres` (named in scratch/database.json, made by the first step), else
    the harness's own SQLite file."""
    if variant != "postgres":
        return None
    import os
    from uuid import uuid4

    import psycopg
    from psycopg import sql

    from tests.support import NO_POSTGRES, TEST_DATABASE_URL, with_search_path

    saved = scratch / "database.json"
    if saved.exists():
        return json.loads(saved.read_text())["url"]
    url = os.environ.get(TEST_DATABASE_URL)
    if not url:
        raise SystemExit(NO_POSTGRES)
    schema = "verify_" + uuid4().hex[:12]
    with psycopg.connect(url, autocommit=True) as db:
        db.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
    found = with_search_path(url, schema)
    saved.write_text(json.dumps({"url": found, "schema": schema}))
    return found


def m1b_tables(url):
    """Every table of the URL's schema as rows of text, for the checks to read."""
    import psycopg
    from psycopg import sql

    with psycopg.connect(url) as db:
        names = [
            row[0]
            for row in db.execute(
                "SELECT table_name FROM information_schema.tables"
                " WHERE table_schema = current_schema()"
            )
        ]
        return {
            name: [
                [None if v is None else str(v) for v in row]
                for row in db.execute(
                    sql.SQL("SELECT * FROM {}").format(sql.Identifier(name))
                )
            ]
            for name in names
        }


def m1b_drop(scratch):
    """Drop the schema `m1b_database` made."""
    import psycopg
    from psycopg import sql

    saved = json.loads((scratch / "database.json").read_text())
    with psycopg.connect(saved["url"], autocommit=True) as db:
        db.execute(
            sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(saved["schema"]))
        )


def m1b_harness(scratch, runtime, database, *, observers=(), model=None):
    """lead.md with a read tool that resolves a secret (`fetch`) and an approved
    write (`publish`); the model calls both, then answers."""
    import hashlib

    from agents.harness import Harness
    from agents.tools import tool
    from kernel.ports import ToolContext

    log = ExecutionLog(scratch / "executions.log")

    @tool
    async def fetch(ctx: ToolContext) -> str:
        """Fetch the latest numbers with the run's token."""
        secret = (await ctx.secret(M1B_TOKEN)).get_secret_value()
        digest = hashlib.sha256(secret.encode()).hexdigest()[:12]
        log.append(f"tool fetch {ctx.run_context.user_id} {digest}")
        return "signups -41%"

    @tool(risk="write", approval=True)
    def publish(text: str) -> str:
        """Publish a report."""
        log.append("tool publish")
        return "published"

    agents = scratch / "agents"
    agents.mkdir(exist_ok=True)
    (agents / "lead.md").write_text(M1B_LEAD)
    script = {
        ("llm:0",): response(
            calls=[
                ("call_0", "fetch", {}),
                ("call_1", "publish", {"text": "Signups fell 41%."}),
            ]
        ),
        ("llm:1",): response(
            calls=[("call_0", "final_answer", {"answer": "Published."})]
        ),
    }
    return Harness.from_dir(
        agents,
        model=model or ScriptedModel(script, log),
        tools=[fetch, publish],
        human=AutoHuman() if runtime == "plain" else None,
        runtime=runtime,
        home=scratch / ".harness",
        observers=observers,
        database=database,
    )


async def m1b_resume(harness, scratch):
    """Approve every open question of the paused run `start` saved, and resume it."""
    from kernel.ports import Paused

    paused = Paused.model_validate_json((scratch / "paused.json").read_text())
    answers = {r.approval_id: harness.approve(r, "verify") for r in paused.requests}
    return await harness.resume(paused, answers)


async def postgres(variant, scratch, step):
    """A paused run on LangGraphHost over Postgres, resumed in a fresh process
    that is killed after the run's last model call, then resumed again (M1b,
    ADR 0046). `inspect` reads the schema's tables and drops it."""
    from kernel.context import RunContext

    url = m1b_database("postgres", scratch)
    if step == "inspect":
        tables = m1b_tables(url)
        m1b_drop(scratch)
        return {"tables": tables}
    harness = m1b_harness(scratch, "langgraph", url)
    if step == "start":
        status = await harness.run(
            "lead",
            "Publish the signups report.",
            thread=THREAD,
            context=RunContext.model_validate(M1B_CONTEXT),
        )
        (scratch / "paused.json").write_text(status.model_dump_json())
    else:
        status = await m1b_resume(harness, scratch)
    return {"status": status.model_dump(mode="json")}


async def credentials(variant, scratch, step):
    """A run whose tool resolves a secret at use (`run`), then its replay in a
    fresh process with no secret set (`replay`) (K6, ADR 0049)."""
    from kernel.context import RunContext
    from tests.support import RaisingModel

    run_file = scratch / "run.json"
    if step == "run":
        harness = m1b_harness(scratch, variant, None)
        status = await harness.run(
            "lead",
            "Publish the signups report.",
            thread=THREAD,
            context=RunContext.model_validate(M1B_CONTEXT),
        )
        if variant == "langgraph":
            answers = {
                r.approval_id: harness.approve(r, "verify") for r in status.requests
            }
            status = await harness.resume(status, answers)
        run_file.write_text(json.dumps({"run_id": status.run_id}))
        return {"status": status.model_dump(mode="json")}

    model = RaisingModel()
    harness = m1b_harness(scratch, variant, None, model=model)
    report = await harness.replay(json.loads(run_file.read_text())["run_id"])
    return {
        "report": report.model_dump(mode="json"),
        "model_requests": len(model.requests),
    }


async def tracing(variant, scratch, step):
    """One trace across a pause: the paused run (`start`) and its resume
    (`resume`) each export spans from their own process to scratch/spans.jsonl
    (P4, ADR 0061)."""
    from kernel.context import RunContext
    from ports.otel import HarnessSpanProcessor, OpenTelemetryObserver
    from tests.support import file_traced, read_spans

    if step == "spans":
        return {"spans": read_spans(scratch / "spans.jsonl")}
    provider, _ = file_traced(scratch / "spans.jsonl")
    provider.add_span_processor(HarnessSpanProcessor())
    database = m1b_database(variant, scratch)
    harness = m1b_harness(
        scratch, "langgraph", database, observers=[OpenTelemetryObserver(provider)]
    )
    if step == "start":
        status = await harness.run(
            "lead",
            "Publish the signups report.",
            thread=THREAD,
            context=RunContext.model_validate(M1B_CONTEXT),
        )
        (scratch / "paused.json").write_text(status.model_dump_json())
    else:
        status = await m1b_resume(harness, scratch)
        if database:
            m1b_drop(scratch)
    provider.shutdown()
    return {"status": status.model_dump(mode="json")}


async def fence(variant, scratch, step):
    """One execution per thread across processes (C6, ADR 0050): `hold` runs a
    tool that waits for scratch/release; `busy` starts `hold` as its own process,
    tries the same thread while it waits, then lets it finish and runs the
    thread once more. `tokens` reads each thread's fencing token."""
    import os
    import subprocess
    import time

    from agents.harness import Harness
    from agents.tools import tool
    from contract.fence import ThreadBusy

    database = m1b_database(variant, scratch)
    if step == "tokens":
        if database:
            tokens = m1b_tables(database)["thread_fences"]
            m1b_drop(scratch)
        else:
            import sqlite3

            with sqlite3.connect(scratch / ".harness" / "harness.sqlite") as db:
                tokens = db.execute("SELECT * FROM thread_fences").fetchall()
        return {"tokens": [[t, int(n)] for t, n in tokens]}

    log = ExecutionLog(scratch / "executions.log")

    @tool
    def wait() -> str:
        """Wait until released."""
        log.append(f"tool wait {os.getpid()}")
        (scratch / "held").touch()
        deadline = time.monotonic() + 60
        while not (scratch / "release").exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        return "released"

    agents = scratch / "agents"
    agents.mkdir(exist_ok=True)
    (agents / "lead.md").write_text(
        "---\ndescription: Waits\ntools: [wait]\n---\nYou wait.\n"
    )
    script = {
        ("llm:0",): response(calls=[("call_0", "wait", {})]),
        ("llm:1",): response(calls=[("call_0", "final_answer", {"answer": "done"})]),
    }
    harness = Harness.from_dir(
        agents,
        model=ScriptedModel(script, log),
        tools=[wait],
        runtime="langgraph",
        home=scratch / ".harness",
        database=database,
    )
    if step == "hold":
        status = await harness.run("lead", "Wait.", thread=THREAD)
        return {"status": status.model_dump(mode="json")}
    holder = subprocess.Popen(
        [sys.executable, __file__, "fence", variant, str(scratch), "hold"],
        stdout=subprocess.PIPE,
        text=True,
    )
    deadline = time.monotonic() + 60
    while not (scratch / "held").exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    try:
        await harness.run("lead", "Wait.", thread=THREAD)
        busy = None
    except ThreadBusy as error:
        busy = str(error)
    (scratch / "release").touch()
    out, _ = holder.communicate(timeout=60)
    held = json.loads(out.strip().splitlines()[-1])
    again = await harness.run("lead", "Wait.", thread=THREAD)
    return {
        "busy": busy,
        "held": held,
        "again": again.model_dump(mode="json"),
    }


async def mcp(variant, scratch, step):
    """An agent file naming an MCP server in mcp.yaml (`run`); its replay in a
    fresh process with the server down (`replay`) (P3, ADR 0059)."""
    from agents.harness import Harness
    from tests.support import FakeMCPServer, RaisingModel, final, mcp_tool

    server = FakeMCPServer(scratch / "mcp")
    agents = scratch / "agents"
    agents.mkdir(exist_ok=True)
    (agents / "lead.md").write_text(
        "---\ndescription: Looks up results\nmcp: [fake]\n---\nLook it up.\n"
    )
    (agents / "mcp.yaml").write_text(
        json.dumps(
            {
                "fake": {
                    "transport": "stdio",
                    "command": server.command(),
                    "tools": {"lookup": {"risk": "read"}},
                }
            }
        )
    )
    run_file = scratch / "run.json"
    try:
        if step == "run":
            server.set_tools(
                [mcp_tool("lookup", content=[{"type": "text", "text": "found"}])]
            )
            model = ScriptedModel(
                {
                    ("llm:0",): response(calls=[("call_0", "lookup", {"value": "x"})]),
                    ("llm:1",): final("found"),
                }
            )
            harness = Harness.from_dir(
                agents, model=model, runtime=variant, home=scratch / ".harness"
            )
            status = await harness.run("lead", "Find it.", thread=THREAD)
            run_file.write_text(json.dumps({"run_id": status.run_id}))
            [reply] = [m for m in model.requests[1].messages if m["role"] == "tool"]
            return {
                "status": status.model_dump(mode="json"),
                "tools_seen": sorted(t.name for t in model.requests[0].tools),
                "tool_reply": reply["parts"][0]["parts"][0]["text"],
                "server_calls": len(server.calls()),
            }
        server.down()
        model = RaisingModel()
        harness = Harness.from_dir(
            agents, model=model, runtime=variant, home=scratch / ".harness"
        )
        report = await harness.replay(json.loads(run_file.read_text())["run_id"])
        return {
            "report": report.model_dump(mode="json"),
            "model_requests": len(model.requests),
            "server_calls": len(server.calls()),
        }
    finally:
        server.close()


# ---- probe (doctor) ---------------------------------------------------------


def probe(variant, scratch):
    """Which public M0 components still raise the T0 stub. Writes only to a temp dir."""

    def attempt(fn):
        try:
            fn()
            return "implemented"
        except NotImplementedError:
            return "stub"
        except Exception as error:  # a real implementation rejecting probe input
            return "implemented (" + type(error).__name__ + ")"

    from agents.harness import Harness
    from agents.prompts import load_prompts
    from agents.toolloop import ToolLoopBrain, delegate_spec
    from contract import approvals, sqlite
    from contract.ledger import LedgerExtension
    from contract.outbox import Outbox
    from features.skills import SkillLibrary
    from kernel.agent import build_registry
    from ports.agui import to_interrupt
    from ports.jsonschema import JsonSchemaValidator
    from ports.recording_observer import RecordingObserver
    from runtimes.langgraph import LangGraphHost

    with tempfile.TemporaryDirectory() as tmp:
        db = Path(tmp) / "probe.sqlite"
        return {
            "PlainHost": attempt(
                lambda: PlainHost(Registry({}, 1), model=None, tools=None)
            ),
            "LangGraphHost": attempt(
                lambda: LangGraphHost(
                    Registry({}, 1), model=None, tools=None, database=db
                )
            ),
            "JsonSchemaValidator": attempt(
                lambda: JsonSchemaValidator().validate({}, {})
            ),
            "build_registry": attempt(lambda: build_registry([])),
            "args_hash": attempt(lambda: approvals.args_hash("t", {})),
            "SQLiteLedgerStore": attempt(lambda: sqlite.SQLiteLedgerStore(db)),
            "SQLiteApprovalStore": attempt(lambda: sqlite.SQLiteApprovalStore(db)),
            "SQLitePinStore": attempt(lambda: sqlite.SQLitePinStore(db)),
            "SQLiteOutboxStore": attempt(lambda: sqlite.SQLiteOutboxStore(db)),
            "SQLiteAttemptStore": attempt(lambda: sqlite.SQLiteAttemptStore(db)),
            "LedgerExtension": attempt(lambda: LedgerExtension(None)),
            "Outbox": attempt(lambda: Outbox(None)),
            "to_interrupt": attempt(lambda: to_interrupt(None)),
            "SkillLibrary": attempt(lambda: SkillLibrary([])),
            "RecordingObserver": attempt(RecordingObserver),
            "ToolLoopBrain": attempt(lambda: ToolLoopBrain("p", "p", [])),
            "delegate_spec": attempt(lambda: delegate_spec("d", "d")),
            "load_prompts": attempt(lambda: load_prompts(Path(tmp))),
            "Harness": attempt(lambda: Harness([], model=None, home=tmp)),
            "SQLiteRecordingStore": attempt(
                lambda: sqlite.SQLiteRecordingStore(db).run("probe")
            ),
        }


# ---- J1–J3: the reference agents (building blocks, ADR 0068) ----------------------

JOURNEY_SCRIPTS = Path(__file__).with_name("journeys")
REPO = Path.cwd()  # verify.py starts each step at the repo root; a journey may chdir
REFERENCE = {"coding": "#157", "recommender": "#158", "chat": "#159"}


def reference_script(name):
    """`journeys/<name>.json`, which the agent's ticket writes: each turn's task and
    scripted replies by effect path (`"agent:0.1/llm:0"`), the kill label, the
    answer, and whether the agent needs the sandbox."""
    from tests.blocks import reference_agent

    reference_agent(name)  # NotImplementedError until the agent's ticket lands
    path = JOURNEY_SCRIPTS / f"{name}.json"
    if not path.exists():
        raise NotImplementedError(f"{REFERENCE[name]}: {path.name}, the {name} journey")
    return json.loads(path.read_text())


def scripted_reply(reply):
    calls = [tuple(c) for c in reply.get("calls", [])]
    return response(reply.get("text", ""), calls=calls)


async def reference(name, variant, scratch, step):
    """One step of a reference agent's journey: `turn-<k>`, `resume-<k>` or
    `approve-<k>`, on a copy of examples/<name>/ in the scratch dir."""
    import shutil

    from agents.harness import Harness
    from kernel.context import RunContext
    from kernel.effects import Choice, Question
    from kernel.ports import Paused
    from tests.blocks import FakeSandboxBackend, reference_agent, reference_tools, seen
    from tests.blocks_scenario import CrashObserver

    spec = reference_script(name)
    scratch = scratch.resolve()
    copy = scratch / name
    if not copy.exists():
        shutil.copytree(reference_agent(name), copy)
    os.chdir(copy)  # an author runs the agent from its folder, as `just run` does
    action, _, k = step.partition("-")
    turn = spec["turns"][int(k)]
    model = ScriptedModel(
        {
            tuple(path.split("/")): scripted_reply(reply)
            for path, reply in turn["script"].items()
        },
        ExecutionLog(scratch / "executions.log"),
    )
    options = (
        {"sandbox": FakeSandboxBackend(scratch / "sandboxes")}
        if spec.get("sandbox")
        else {}
    )
    harness = Harness.from_dir(
        copy / "agents",
        model=model,
        tools=reference_tools(name),
        runtime="langgraph",
        home=scratch / "home",
        # `before_tool:<name>`, `after_tool:<name>` and `after_saved:<path>` kill
        # between saved steps, so a resume repeats no model call
        observers=[CrashObserver()],
        **options,
    )
    thread = f"{THREAD}-{name}"
    saved = scratch / "status.json"
    context = RunContext(user_id="verify-user", tenant_id="verify-tenant")
    if action == "turn":
        status = await harness.run(name, turn["task"], thread=thread, context=context)
    elif action == "approve":
        paused = Paused.model_validate_json(saved.read_text())
        answers = {}
        for request in paused.requests:
            if isinstance(request, Question):
                fields = turn["choices"][request.text]
                answers[request.question_id] = Choice(answerer="verify", **fields)
            else:
                answers[request.approval_id] = Harness.approve(request, "verify")
        status = await harness.resume(thread, answers)
    else:
        status = await harness.resume(thread, {})
    saved.write_text(status.model_dump_json())
    return {
        "status": status.model_dump(mode="json"),
        "copy": str(copy),
        "seen": [seen(request) for request in model.requests],  # each call's view
    }


# ---- J5: workers (M2b, #53) --------------------------------------------------


async def workers(variant, scratch, step="run"):
    """Two worker processes on one Postgres schema (S7): `w1` is killed in its
    second step of `counter`, `w2` (idle until then) takes the run over once the
    lease expires and finishes it. The pool's clock is moved on, not waited for."""
    from tests.workers import FakeClock, WorkerPool

    database = m1b_database("postgres", scratch)
    pool_root = scratch / "pool"
    pool = WorkerPool(pool_root, database, FakeClock(pool_root / "clock"))
    try:
        pool.start("w1", scenario="versions", crash="tool:step:b")
        run_id = await pool.submit("verify", "counter", "Count", scenario="versions")
        pool.wait(lambda: pool.claims("verify"), "w1 claims the run")
        pool.start("w2", scenario="versions")
        killed = pool.wait_exit("w1")
        pool.clock.advance(16)  # past w1's 15 s lease
        done = pool.wait_status("verify", "done")
        return {
            "run_id": run_id,
            "killed": killed,
            "status": done,
            "claims": [
                {k: c[k] for k in ("worker", "token", "run_id")}
                for c in pool.claims("verify")
            ],
            "executions": dict(pool.executions()),
        }
    finally:
        pool.close()
        m1b_drop(scratch)


# ---- J6: the data agent (M3, #229) ------------------------------------------------


async def data_agent(variant, scratch, step="start"):
    """The data agent from examples/, on LangGraph in its own folder, played by a
    FunctionModel behind PydanticAIModel (tests/data_agent.py `Investigator`),
    under a user day spend limit of $0.0075 from HARNESS_SPEND, as `just run` and
    `just resume` read it (ADR 0117). Steps: `start` (pauses at the limit),
    `answer` (`just resume <thread> --answer <id> allow`, killed by
    `CRASH_AT=model_call:<n>` mid-investigation), `resume` (a fresh process
    resumes the thread, allowing any later spend question, to the end)."""
    import csv
    import shutil
    from decimal import Decimal
    from threading import Lock

    from pydantic_ai.models.function import FunctionModel

    from agents import cli
    from agents.harness import Harness
    from contract.spend import SpendLimit
    from kernel.context import RunContext
    from kernel.effects import Question
    from kernel.ports import Paused
    from ports.model import PydanticAIModel
    from tests.blocks import reference_agent
    from tests.data_agent import Investigator

    scratch = scratch.resolve()
    copy = scratch / "data_agent"
    if not copy.exists():
        shutil.copytree(reference_agent("data_agent"), copy)
    os.chdir(copy)  # `just run` and `just resume` work on ./agents and ./.harness
    # The first two scripted calls each cost $0.00375. Pause on the lead
    # before it delegates, then allow enough for the full investigation.
    limit = SpendLimit(
        scope="user", window="day", usd="0.0075", allow_usd="0.10", ceiling="0.12"
    )
    os.environ["HARNESS_SPEND"] = json.dumps([limit.model_dump(mode="json")])
    truth = json.loads((copy / "data" / "truth.json").read_text())
    people = next(
        p.stem
        for p in sorted((copy / "data").glob("*.csv"))
        if any("email" in c for c in next(csv.reader(p.open())))
    )
    log = ExecutionLog(scratch / "executions.log")
    call_lock = Lock()

    def counted(n):
        with call_lock:
            log.append("llm")
            crash_at(f"model_call:{sum(log.counts().values())}")

    script = Investigator(truth, people, on_call=counted)

    class JourneyModel(PydanticAIModel):
        def ceiling(self, request):
            # Every scripted response has fixed token usage, including the
            # response lost to the crash. Use that bound for its recovery charge.
            return Decimal("0.00375")

    model = JourneyModel(FunctionModel(script, model_name="claude-sonnet-4-5"))
    thread = f"{THREAD}-data-agent"
    saved = scratch / "status.json"
    if step == "start":
        harness = Harness.from_dir(
            copy / "agents",
            model=model,
            runtime="langgraph",
            home=copy / ".harness",
            spend=[limit],
        )
        context = RunContext(user_id="verify-user", tenant_id="verify-tenant")
        status = await harness.run(
            "data_agent", "Why did sessions drop?", thread=thread, context=context
        )
        saved.write_text(status.model_dump_json())
        return {"status": status.model_dump(mode="json")}
    if step == "answer":
        argv = [thread, "--json", "--runtime", "langgraph"]
        paused = Paused.model_validate_json(saved.read_text())
        for request in paused.requests:
            if isinstance(request, Question):
                argv += ["--answer", request.question_id, "allow"]
        return {"exit": await asyncio.to_thread(cli.resume, argv, model=model)}
    # resume: a fresh process continues the killed run, allowing any later
    # spend question, until it finishes
    from kernel.effects import Choice

    harness = Harness.from_dir(
        copy / "agents",
        model=model,
        runtime="langgraph",
        home=copy / ".harness",
        spend=[limit],
    )
    status = await harness.resume(thread, {})
    for _ in range(5):
        if not isinstance(status, Paused):
            break
        allow = {
            r.question_id: Choice(option_id="allow", answerer="verify")
            for r in status.requests
            if isinstance(r, Question)
        }
        status = await harness.resume(thread, allow)
    return {
        "status": status.model_dump(mode="json"),
        "calls": sum(log.counts().values()),
        "planted_slice": truth["slice"]["value"],
    }


JOURNEYS = {
    "loop": loop,
    "human": human,
    "tools": tools,
    "fail-closed": fail_closed,
    "ledger": ledger,
    "subagents": subagents,
    "simple": simple_path,
    "model": model_port,
    "replay": replay,
    "cost": cost,
    "postgres": postgres,
    "credentials": credentials,
    "tracing": tracing,
    "fence": fence,
    "mcp": mcp,
    "probe": probe,
    "workers": workers,
    "data_agent": data_agent,
    **{
        name: (
            lambda variant, scratch, step="turn-0", name=name: reference(
                name, variant, scratch, step
            )
        )
        for name in REFERENCE
    },
}


# ---- J4: the run API in a server process (M2a, #179) ------------------------------


def server_step(variant, scratch, op, url, *args):
    """One HTTP step against tests/server_app.py's `journey` server at `url`.

    The server runs in its own process, which verify.py starts, kills and
    restarts between steps; this step only talks HTTP. A 500 whose cause the
    server logged as a stub's NotImplementedError reports that stub.
    """
    import httpx

    from tests.server import parse_sse, trusted_headers
    from tests.server_app import STEER

    folder = Path(scratch) / "server"
    client = httpx.Client(
        base_url=url, headers=trusted_headers("alice", "acme"), timeout=30
    )

    def checked(response):
        if response.status_code == 500:
            import time

            log = folder / "server.log"
            for _ in range(50):  # the server logs the error after it answers
                text = log.read_text(errors="replace") if log.exists() else ""
                stub = [x for x in text.splitlines() if "NotImplementedError" in x]
                if stub:
                    raise NotImplementedError(stub[-1].strip())
                time.sleep(0.1)
        return response

    def events(thread, run, last=None):
        headers = {} if last is None else {"Last-Event-ID": str(last)}
        response = checked(
            client.get(f"/threads/{thread}/runs/{run}/stream", headers=headers)
        )
        return response.status_code, [
            {"id": e.id, "event": e.event, "data": e.data}
            for e in parse_sse(response.text)
        ]

    if op == "start":
        task, *existing = args
        body = {"agent": "lead", "task": task}
        if existing:
            [thread] = existing
            body["fresh"] = True
        else:
            made = checked(client.post("/threads"))
            thread = made.json()["thread_id"]
        started = checked(client.post(f"/threads/{thread}/runs", json=body))
        return {"code": started.status_code, "thread": thread, **started.json()}
    thread, run = args[0], args[1]
    if op == "steer":
        sent = checked(
            client.post(
                f"/threads/{thread}/runs/{run}/input",
                json={"message": STEER, "kind": "steer"},
            )
        )
        return {"code": sent.status_code, "message": STEER}
    if op == "cancel":
        return {
            "code": checked(
                client.post(f"/threads/{thread}/runs/{run}/cancel")
            ).status_code
        }
    if op == "runs":
        listed = checked(client.get(f"/threads/{thread}/runs"))
        return {"code": listed.status_code, "runs": listed.json()}
    if op == "drop":
        with client.stream("GET", f"/threads/{thread}/runs/{run}/stream") as stream:
            stream.raise_for_status()
            frame = []
            for line in stream.iter_lines():
                if line:
                    frame.append(line)
                else:
                    found = parse_sse("\n".join(frame) + "\n\n")
                    if found:
                        [event] = found
                        return {
                            "id": event.id,
                            "event": event.event,
                            "data": event.data,
                        }
                    frame.clear()
        raise ValueError("the stream ended before its first event")
    if op == "stream":
        code, found = events(thread, run, int(args[2]) if len(args) > 2 else None)
        return {"code": code, "events": found}
    if op == "approve":
        _, found = events(thread, run)
        [interrupt] = found[-1]["data"]["outcome"]["interrupts"]
        [card] = [
            event["data"]["value"]
            for event in found
            if event["data"].get("name") == "a2ui"
        ]
        resumed = checked(
            client.post(
                f"/threads/{thread}/runs/{run}/resume",
                json={
                    "version": "v0.9",
                    "action": {
                        "name": "approve",
                        "surfaceId": card[0]["createSurface"]["surfaceId"],
                        "sourceComponentId": "approve",
                        "timestamp": "2026-12-19T00:00:00Z",
                        "context": {
                            "approval_id": interrupt["id"],
                            "approved": True,
                            "args_hash": interrupt["metadata"]["args_hash"],
                            "message": "",
                        },
                    },
                },
            )
        )
        return {"code": resumed.status_code, "interrupt": interrupt["id"]}
    raise ValueError(f"unknown server step {op!r}")


JOURNEYS["server"] = server_step


def main(journey, variant, scratch, *step):
    scratch = Path(scratch)
    scratch.mkdir(parents=True, exist_ok=True)
    result = JOURNEYS[journey](variant, scratch, *step)
    return asyncio.run(result) if asyncio.iscoroutine(result) else result


if __name__ == "__main__":
    try:
        print(json.dumps(main(*sys.argv[1:])))
    except NotImplementedError as error:
        frame = traceback.extract_tb(error.__traceback__)[-1]
        where = f"{Path(frame.filename).resolve().relative_to(REPO)}:{frame.name}"
        print(
            json.dumps({"stub": "NotImplementedError", "message": str(error) or where})
        )
