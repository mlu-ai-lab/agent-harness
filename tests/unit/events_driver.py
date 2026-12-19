"""A small event-stream scenario for ticket #9, in process or one call per process.

python -m tests.unit.events_driver <folder> <plain|langgraph> <start|resume|approve>

Prints one JSON line: the run status and the outbox. `CRASH_AT=<label>` kills the
process (exit 9) where a double calls `crash_at(label)`: `after_emit:/<path>`
right after the step at `<path>` wrote an event, `after_start` right after a
segment's RUN_STARTED, `after_<TYPE>:/<path>` right after the step at `<path>`
wrote an event of that type. The child's first model call answers differently
when it runs again, as a live model may. Every emit call, written or deduped, is logged to
`emits.log` as `<pid> <step path> <type>`, so a test can tell a step that
re-emitted from one that never ran again.
"""

import asyncio
import json
import os
import sys
from pathlib import Path

from contract.approvals import ApprovalsExtension
from contract.events import Shown, ShownCall
from contract.ledger import LedgerExtension
from contract.outbox import Outbox
from contract.sqlite import (
    SQLiteApprovalStore,
    SQLiteAttemptStore,
    SQLiteLedgerStore,
    SQLiteOutboxStore,
)
from kernel.agent import Registry, make_agent
from kernel.effects import CallLLM, Decision, RunAgent, ToolCall
from kernel.ports import Paused
from ports.agui import AgUiSink
from ports.jsonschema import JsonSchemaValidator
from runtimes.langgraph import LangGraphHost
from runtimes.plain import PlainHost
from tests.support import (
    AutoHuman,
    CrashSink,
    ExecutionLog,
    ScriptBrain,
    ScriptedModel,
    Tools,
    call,
    crash_at,
    response,
    spec,
    stores,
    text,
)


class Showing(ScriptBrain):
    """A scripted brain that shows its model messages the way a tool-loop brain would.

    The calls of `llm:<n>` become the effects of turn n + 1, in listed order:
    delegate tools become `agent:<n+1>.<i>`, other tools `tool:<n+1>.<i>`.
    """

    def show(self, effect_id, message):
        turn = int(effect_id.removeprefix("llm:")) + 1
        calls = []
        for index, item in enumerate(tool_calls(message)):
            kind = "agent" if item["name"] in self.delegates else "tool"
            call = ToolCall(id=item["id"], name=item["name"], args=item["args"])
            calls.append(ShownCall(effect_id=f"{kind}:{turn}.{index}", call=call))
        return Shown(text=text(message), calls=calls)


def tool_calls(message):
    return [p for p in message["parts"] if p["type"] == "tool_call"]


def llm(turn):
    return [CallLLM(effect_id=f"llm:{turn}", messages=[])]


def brains(*, showing=True, gated=True):
    cls = Showing if showing else ScriptBrain
    echo = spec("echo")
    pause = spec("pause", risk="write", idempotent=True, requires_approval=gated)
    root = cls(
        [
            llm(0),
            [
                RunAgent(effect_id="agent:1.0", agent="child", task="small"),
                call(effect_id="tool:1.1", call_id="call_1", args={"value": "a"}),
            ],
            llm(2),
            [call(effect_id="tool:3.0", args={"value": "b"})],  # call_0 again
            llm(4),
        ],
        tools=[echo],
        delegates={"delegate_child": "child"},
    )
    child = cls(
        [llm(0), lambda state: [follow(state.results[-1])]],
        name="child",
        tools=[pause],
    )
    return [root, child]


def follow(folded):
    """The child's call, as the model step it folded asked for it."""
    [asked] = tool_calls(folded["value"]["message"])
    return call("pause", effect_id="tool:1.0", call_id=asked["id"], args=asked["args"])


def child_answer(log):
    """A live model may answer differently when a step runs again after a kill."""

    def answer(request):
        if log is None or log.counts()["llm /agent:1.0/llm:0"] == 1:
            return response("pausing", calls=[("call_0", "pause", {"value": "x"})])
        return response("changed", calls=[("call_7", "pause", {"value": "y"})])

    return answer


def script(log=None):
    return ScriptedModel(
        {
            ("llm:0",): response(
                calls=[
                    ("call_0", "delegate_child", {"task": "small"}),
                    ("call_1", "echo", {"value": "a"}),
                ]
            ),
            ("llm:2",): response(calls=[("call_0", "echo", {"value": "b"})]),
            ("llm:4",): response("all done"),
            ("agent:1.0", "llm:0"): child_answer(log),
        },
        log,
    )


class LoggingSink(CrashSink):
    """Logs every emit, then may kill the process like the crash suite's sink."""

    def __init__(self, inner, log):
        super().__init__(inner)
        self.log = log

    def emit(self, scope, key, event):
        self.inner.emit(scope, key, event)
        self.log.append(f"{os.getpid()} /{'/'.join(scope.path)} {event['type']}")
        crash_at("after_emit:/" + "/".join(scope.path))
        crash_at(f"after_{event['type']}:/" + "/".join(scope.path))
        if event["type"] == "RUN_STARTED":
            crash_at("after_start")


def build(folder, runtime, *, showing=True, gated=True, sink=None, log=None):
    db = stores(folder).database
    outbox = Outbox(SQLiteOutboxStore(db))
    extensions = [
        LedgerExtension(SQLiteLedgerStore(db)),
        ApprovalsExtension(SQLiteApprovalStore(db)),
    ]
    agents = [
        make_agent(b, extensions=extensions)
        for b in brains(showing=showing, gated=gated)
    ]
    plain = runtime == "plain"
    host = (PlainHost if plain else LangGraphHost)(
        Registry(agents={a.brain.name: a for a in agents}, run_step_budget=50),
        model=script(log),
        tools=Tools(log=log),
        human=AutoHuman() if plain else None,
        sink=sink or AgUiSink(outbox),
        validator=JsonSchemaValidator(),
        attempts=SQLiteAttemptStore(db),
        database=db,
    )
    return host, outbox


async def main(folder: Path, runtime: str, mode: str):
    log = ExecutionLog(folder / "executions.log")
    db = stores(folder).database
    sink = LoggingSink(
        AgUiSink(Outbox(SQLiteOutboxStore(db))), ExecutionLog(folder / "emits.log")
    )
    host, outbox = build(folder, runtime, sink=sink, log=log)
    saved = folder / "status.json"
    if mode == "start":
        status = await host.start("thread", "test", "task")
    elif mode == "resume":
        status = await host.resume("thread", {})
    else:
        paused = Paused.model_validate_json(saved.read_text())
        status = await host.resume(
            "thread",
            {
                r.approval_id: Decision(
                    approved=True, args_hash=r.args_hash, approver="Mi"
                )
                for r in paused.requests
            },
        )
    saved.write_text(status.model_dump_json())
    return {"status": status.model_dump(mode="json"), "events": outbox.read()}


if __name__ == "__main__":
    print(json.dumps(asyncio.run(main(Path(sys.argv[1]), *sys.argv[2:]))))
