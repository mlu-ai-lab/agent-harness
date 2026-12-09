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
            return [
                Done(answer=[r["value"]["message"]["content"] for r in state.results])
            ]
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
        }


JOURNEYS = {
    "loop": loop,
    "human": human,
    "tools": tools,
    "fail-closed": fail_closed,
    "ledger": ledger,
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
