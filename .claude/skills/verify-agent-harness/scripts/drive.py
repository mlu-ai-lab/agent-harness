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
    if live:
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
    return {
        "report": report.model_dump(mode="json"),
        "model_requests": len(model.requests),
    }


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
    "probe": probe,
}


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
        where = f"{Path(frame.filename).resolve().relative_to(Path.cwd())}:{frame.name}"
        print(
            json.dumps({"stub": "NotImplementedError", "message": str(error) or where})
        )
