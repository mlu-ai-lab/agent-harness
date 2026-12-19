"""Fresh-process driver for the lost-call edges of a capped LangGraphHost run
(K11, ADR 0062: #126, #127, #129). Built like `cost_driver`: model calls at
llm:0, llm:2 and llm:4, a write tool between them; every call costs PRICE.

python -m tests.unit.lost_call_driver <folder> <start|resume> <cap> [option ...]

Options: `ceiling=<usd>`, the most the model port says each request can cost;
`sink`, the run's events go to a sink; `record`, a Recorder writes the run to the
folder's database; `legacy`, save inputs without the model outcome marker; `fail`,
return a model failure at llm:2.
No AttemptStore, as for a LangGraphHost a caller builds. `CRASH_AT` kills the
process (exit 9): `after_llm:/<path>` as the model answers, `after_emit:/<path>`
after a step's event, `after_finished:/<path>` once the Recorder saw a step
finish. Prints one JSON line: the run's result.
"""

import asyncio
import json
import sys
from decimal import Decimal
from pathlib import Path

from contract.ledger import LedgerExtension
from contract.sqlite import SQLiteLedgerStore, SQLiteRecordingStore
from kernel.agent import Registry, make_agent
from kernel.effects import CallLLM, ModelFailure
from kernel.ports import Finished
from ports.jsonschema import JsonSchemaValidator
from ports.replay import Recorder
from runtimes.langgraph import LangGraphHost
from tests.support import (
    CrashSink,
    ExecutionLog,
    MemorySink,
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

TURNS = [
    [CallLLM(effect_id=f"llm:{n}", messages=[])]
    if n % 2 == 0
    else [call("record", effect_id=f"tool:{n}.0")]
    for n in range(6)
]
SCRIPT = {(f"llm:{n}",): response("x") for n in (0, 2, 4)}


class ShowingBrain(ScriptBrain):
    """Shows each model message's text, so a model step writes events."""

    def show(self, effect_id, message):
        return {"text": text(message)}


class BoundedModel(ScriptedModel):
    """A scripted model whose port bounds every request at `bound` dollars."""

    def __init__(self, script, log, bound: Decimal):
        super().__init__(script, log)
        self.bound = bound

    def ceiling(self, request):
        return self.bound


class CrashAfterFinished:
    """Kills the process once the observers before it saw a step finish."""

    def effect_finished(self, ctx, effect, result, usage):
        crash_at("after_finished:/" + "/".join(ctx.path))

    def __getattr__(self, name):
        return lambda *args: None


class LegacyInputHost(LangGraphHost):
    """Write the old start shape for the legacy sinkless layout test."""

    async def _invoke(self, graph, thread_id, input, execution):
        if isinstance(input, dict):
            input = {
                key: value
                for key, value in input.items()
                if key != "model_outcome_layout"
            }
        return await super()._invoke(graph, thread_id, input, execution)


def build(folder: Path, options: list[str]) -> LangGraphHost:
    db = stores(folder).database
    log = ExecutionLog(folder / "executions.log")
    brain = ShowingBrain(TURNS, tools=[spec("record", risk="write")])
    agent = make_agent(brain, extensions=[LedgerExtension(SQLiteLedgerStore(db))])
    bounds = [Decimal(o.removeprefix("ceiling=")) for o in options if "=" in o]
    script = dict(SCRIPT)
    if "fail" in options:
        script[("llm:2",)] = ModelFailure("permanent", "provider failed")
    model = (
        BoundedModel(script, log, bounds[0]) if bounds else ScriptedModel(script, log)
    )
    observers = (
        [Recorder(SQLiteRecordingStore(db)), CrashAfterFinished()]
        if "record" in options
        else []
    )
    host = LegacyInputHost if "legacy" in options else LangGraphHost
    return host(
        Registry(agents={"test": agent}, run_step_budget=50),
        model=model,
        tools=Tools(log=log),
        validator=JsonSchemaValidator(),
        sink=CrashSink(MemorySink()) if "sink" in options else None,
        observers=observers,
        database=db,
    )


async def main(folder: Path, mode: str, cap: float, options: list[str]) -> dict:
    host = build(folder, options)
    if mode == "start":
        status = await host.start("thread", "test", "task", max_cost_usd=cap)
    else:
        status = await host.resume("thread", {})
    assert isinstance(status, Finished)
    return status.result.model_dump(mode="json")


if __name__ == "__main__":
    folder, mode, cap, *options = sys.argv[1:]
    result = asyncio.run(main(Path(folder), mode, float(cap), options))
    print(json.dumps({"result": result}))
