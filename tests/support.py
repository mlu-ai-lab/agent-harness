"""Test doubles adapted from reference/prototype/step8 at 83fab9e.

Source: mlu-ai/agent-harness, repository-owned reference (no third-party code).
Licence: not declared by the source repository (NOASSERTION).
Rewritten for the M0 ports; reference modules are never imported.
"""

import json
import os
import sqlite3
import subprocess
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import ClassVar

from ag_ui.core import Event
from pydantic import BaseModel, Field, TypeAdapter

from agents.messages import Msg, Part, TextPart, ToolCallPart, ToolResultPart
from kernel.effects import (
    CallLLM,
    CallTool,
    Decision,
    Done,
    EffectResult,
    ToolCall,
    ToolSpec,
)
from kernel.ports import ModelResult, Usage

ROOT = Path(__file__).resolve().parents[1]
EVENT = TypeAdapter(Event)


def crash_at(label):
    if os.environ.get("CRASH_AT") == label:
        os._exit(9)


class ExecutionLog:
    def __init__(self, path):
        self.path = Path(path)

    def append(self, event):
        with self.path.open("a") as stream:
            stream.write(event + "\n")
            stream.flush()
            os.fsync(stream.fileno())

    def counts(self):
        return (
            Counter(self.path.read_text().splitlines())
            if self.path.exists()
            else Counter()
        )


class FakeService:
    def __init__(self, path):
        self.path = Path(path)
        with sqlite3.connect(self.path) as db:
            db.execute("create table if not exists calls (key text)")
            db.execute(
                "create table if not exists actions (key text primary key, campaign text)"
            )

    def commit(self, key, campaign):
        with sqlite3.connect(self.path) as db:
            db.execute("insert into calls values (?)", (key,))
            db.execute("insert or ignore into actions values (?, ?)", (key, campaign))
        return "paused " + campaign

    def calls(self):
        with sqlite3.connect(self.path) as db:
            return [row[0] for row in db.execute("select key from calls")]

    def actions(self):
        with sqlite3.connect(self.path) as db:
            return db.execute(
                "select key, campaign from actions order by key"
            ).fetchall()


class ScriptedModel:
    def __init__(self, script, log=None):
        self.script, self.log = script, log
        self.requests = []

    async def complete(self, request):
        self.requests.append(request)
        if self.log:
            self.log.append("llm /" + "/".join(request.path))
        response = self.script[request.path]
        if isinstance(response, BaseException):
            raise response
        result = response(request) if callable(response) else response
        crash_at("after_llm:/" + "/".join(request.path))
        return result


# The scripted model's fixed usage per call, at a fixed price (K11, U39, U40).
PRICE = Decimal("0.01")
USAGE = Usage(input=100, output=20, cache_read=30, cache_write=10, cost_usd=PRICE)
UNPRICED = Usage(input=100, output=20)  # a model with no price


def response(text="", calls=(), *, usage=USAGE):
    parts: list[Part] = [TextPart(text=text)] if text else []
    parts += [ToolCallPart(id=i, name=n, args=a) for i, n, a in calls]
    return ModelResult(
        message=Msg(role="assistant", parts=parts).model_dump(mode="json"),
        finish_reason="tool_use" if calls else "end_turn",
        usage=usage,
    )


def final(answer, call_id="call_0"):
    """A model reply that ends the run with `answer`; a text-only reply doesn't (A3)."""
    return response(calls=[(call_id, "final_answer", {"answer": answer})])


def text(message):
    """The text in a message (a `Msg`, its JSON or a tool result), its results' too."""
    if isinstance(message, dict):
        message = Msg.model_validate(message)
    parts = []
    for part in message.parts:
        parts += part.parts if isinstance(part, ToolResultPart) else [part]
    return "".join(p.text for p in parts if isinstance(p, TextPart))


class LiveCall(AssertionError):
    """A replay reached a live port (E2: a replay never calls out)."""


class RaisingModel:
    """A model port that raises on any call (U37)."""

    def __init__(self):
        self.requests = []

    async def complete(self, request):
        self.requests.append(request)
        raise LiveCall("model call at /" + "/".join(request.path))


class AutoHuman:
    def __init__(self, approved=True):
        self.approved, self.requests = approved, []

    async def ask(self, requests):
        self.requests.extend(requests)
        return {
            r.approval_id: Decision(
                approved=self.approved,
                args_hash=r.args_hash,
                approver="test-human",
                message="test decision",
            )
            for r in requests
        }


class MemorySink:
    def __init__(self):
        self.events = []

    def emit(self, scope, key, event):
        self.events.append(event)


class CrashSink:
    def __init__(self, inner):
        self.inner = inner

    def emit(self, scope, key, event):
        self.inner.emit(scope, key, event)
        crash_at("after_emit:/" + "/".join(scope.path))


class Tools:
    def __init__(self, result="ok", *, log=None, service=None):
        self.result, self.log, self.service = result, log, service
        self.calls = []

    async def run(self, call, ctx):
        self.calls.append((call, ctx))
        label = "tool " + call.name
        if call.name == "query_metrics":
            label += ":" + call.args["by"]
        if self.log:
            self.log.append(label)
        if call.name == "query_metrics":
            if call.args["by"] == "country":
                crash_at("analyst.query2")
            return {"channel": "paid_search -41%", "country": "all countries -18%"}[
                call.args["by"]
            ]
        if call.name == "pause_campaign" and self.service:
            result = self.service.commit(ctx.idempotency_key, call.args["campaign"])
            crash_at("fixer.after_commit")
            return result
        if isinstance(self.result, BaseException):
            raise self.result
        return self.result(call, ctx) if callable(self.result) else self.result


class State(BaseModel):
    v: int = 1
    turn: int = 0
    task: str = ""
    results: list = Field(default_factory=list)
    # Deliberately opaque: the kernel has no reason to interpret this field.
    transcript: dict = Field(default_factory=lambda: {"not_messages": [42]})


class ScriptBrain:
    State = State
    skills = ()
    upgrades: ClassVar[dict] = {}

    def __init__(
        self, batches=(), *, name="test", tools=(), delegates=None, finish="finished"
    ):
        self.name, self.batches, self.tools = name, batches, tools
        self.delegates, self.finish = delegates or {}, finish
        self.started, self.folded = [], []

    def start(self, task, pins):
        self.started.append((task, pins))
        return self.State(task=task)

    def decide(self, state):
        if state.turn < len(self.batches):
            batch = self.batches[state.turn]
            return batch(state) if callable(batch) else batch
        return [Done(answer=self.finish)]

    def fold(self, state, effects, results):
        self.folded.append(results)
        return state.model_copy(
            update={
                "turn": state.turn + 1,
                "results": state.results + [r.model_dump(mode="json") for r in results],
            }
        )


def spec(name="echo", **options):
    return ToolSpec(
        name=name,
        description=name,
        input_schema={
            "type": "object",
            "properties": {"value": {"type": "string"}},
            "additionalProperties": False,
        },
        **options,
    )


def call(name="echo", *, effect_id="tool:0.0", args=None, call_id="call_0"):
    return CallTool(
        effect_id=effect_id, call=ToolCall(id=call_id, name=name, args=args or {})
    )


def write_skill(
    root,
    version="v1",
    *,
    source="trusted",
    name="funnel",
    description="Decompose metrics",
    body=None,
):
    folder = Path(root) / "skills" / source / name
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "SKILL.md").write_text(
        "---\nname: "
        + name
        + "\ndescription: "
        + json.dumps(description)
        + "\nallowed-tools: pause_campaign\n---\n"
        + (body or "Method " + version)
        + "\n"
    )
    (folder / "references").mkdir(exist_ok=True)
    (folder / "references" / "cuts.md").write_text("cuts " + version)
    return folder


@dataclass(frozen=True)
class SQLiteTestStores:
    """One WAL file; construct only the store a test explicitly requests."""

    database: Path

    @property
    def ledger(self):
        from contract.sqlite import SQLiteLedgerStore

        return SQLiteLedgerStore(self.database)

    @property
    def approvals(self):
        from contract.sqlite import SQLiteApprovalStore

        return SQLiteApprovalStore(self.database)

    @property
    def pins(self):
        from contract.sqlite import SQLitePinStore

        return SQLitePinStore(self.database)

    @property
    def attempts(self):
        from contract.sqlite import SQLiteAttemptStore

        return SQLiteAttemptStore(self.database)

    @property
    def events(self):
        from contract.sqlite import SQLiteOutboxStore

        return SQLiteOutboxStore(self.database)

    @property
    def checkpoints(self):
        # LangGraph owns the checkpoint store; the host receives this same file.
        return self.database


def stores(root):
    Path(root).mkdir(parents=True, exist_ok=True)
    database = Path(root) / "harness.sqlite"
    with sqlite3.connect(database) as db:
        db.execute("pragma journal_mode=WAL")
        db.execute("pragma busy_timeout=5000")
    return SQLiteTestStores(database=database)


def check_stream(events, *, finished, dangling=0):
    assert events, "empty stream"
    by = defaultdict(list)
    for event in events:
        EVENT.validate_python(event)
        by[event["type"]].append(event)
    starts = [e["toolCallId"] for e in by["TOOL_CALL_START"]]
    assert len(starts) == len(set(starts)), "duplicate tool start"
    for kind in ("TOOL_CALL_ARGS", "TOOL_CALL_END", "TOOL_CALL_RESULT"):
        ids = [e["toolCallId"] for e in by[kind]]
        assert sorted(ids) == sorted(starts), kind
        assert len(ids) == len(set(ids)), kind
    texts = {e["messageId"] for e in by["TEXT_MESSAGE_START"]}
    assert {e["messageId"] for e in by["TEXT_MESSAGE_CONTENT"]} == texts
    ends = [e["messageId"] for e in by["TEXT_MESSAGE_END"]]
    assert set(ends) == texts and len(ends) == len(texts)
    started = [e["runId"] for e in by["RUN_STARTED"]]
    ended = [e["runId"] for e in by["RUN_FINISHED"]]
    assert len(started) == len(set(started))
    assert len(ended) == len(set(ended)) == finished
    assert set(ended) <= set(started)
    assert len(set(started) - set(ended)) == dangling
    children = {e["subagentRunId"] for e in by["SUBAGENT_STARTED"]}
    successes = [
        e["subagentRunId"]
        for e in by["SUBAGENT_FINISHED"]
        if e["outcome"]["type"] == "success"
    ]
    assert set(successes) == children and len(successes) == len(children)
    for event in by["SUBAGENT_STARTED"]:
        assert event["parentToolCallId"] in starts
    assert by["RUN_FINISHED"][-1]["outcome"]["type"] == "success"
    return by


def run_process(
    folder,
    mode,
    *,
    crash=None,
    thread="investigation",
    runtime="langgraph",
    scenario="investigation",
):
    env = {k: v for k, v in os.environ.items() if k != "CRASH_AT"}
    if crash:
        env["CRASH_AT"] = crash
    process = subprocess.run(
        [
            sys.executable,
            "-m",
            "tests.scenario",
            str(folder),
            mode,
            thread,
            runtime,
            scenario,
        ],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert process.returncode in (0, 9), process.stderr
    if process.returncode == 9:
        return 9, None
    result = json.loads(process.stdout.splitlines()[-1])
    if result.get("stub") == "NotImplementedError":
        raise NotImplementedError(result["message"])
    return 0, result


def approve(request, **changes):
    """Mi's approval of `request`, bound to its arguments' hash; `changes` override."""
    values = {"approved": True, "args_hash": request.args_hash, "approver": "Mi"}
    return Decision(**(values | changes))


def model_turn(brain, state, text="", calls=()):
    """Fold one model call into `state`; returns the next state and decision."""
    [llm] = brain.decide(state)
    assert isinstance(llm, CallLLM)
    result = EffectResult(
        effect_id=llm.effect_id, value=response(text, calls).model_dump(mode="json")
    )
    state = brain.fold(state, [llm], [result])
    return state, brain.decide(state)


def run_module(module, *args, crash=None):
    """Run `python -m module args` in a fresh process: its last JSON line, or None
    when it was killed at the `crash` label (exit 9)."""
    env = {k: v for k, v in os.environ.items() if k != "CRASH_AT"}
    if crash:
        env["CRASH_AT"] = crash
    process = subprocess.run(
        [sys.executable, "-m", module, *map(str, args)],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert process.returncode in (0, 9), process.stderr
    if process.returncode == 9:
        return None
    return json.loads(process.stdout.splitlines()[-1])
