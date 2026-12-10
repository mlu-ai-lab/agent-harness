"""Fresh-process driver for a capped LangGraphHost run that a test kills.

python -m tests.unit.cost_driver <folder> <start|resume> [cap]

The run's cap (0.02 unless given) is given only to `start`; `resume` must read
it back from the saved run. Prints one JSON line: the run's result. `CRASH_AT=<label>` kills
the process (exit 9) where the scripted model calls `crash_at(label)`.
"""

import asyncio
import json
import sys
from pathlib import Path

from contract.ledger import LedgerExtension
from contract.sqlite import SQLiteLedgerStore
from kernel.agent import Registry, make_agent
from kernel.effects import CallLLM
from kernel.ports import Finished
from ports.jsonschema import JsonSchemaValidator
from runtimes.langgraph import LangGraphHost
from tests.support import (
    ExecutionLog,
    ScriptBrain,
    ScriptedModel,
    Tools,
    call,
    response,
    spec,
    stores,
)


def build(folder: Path) -> LangGraphHost:
    db = stores(folder).database
    turns = [
        [CallLLM(effect_id=f"llm:{n}", messages=[])]
        if n % 2 == 0
        else [call("record", effect_id=f"tool:{n}.0")]
        for n in range(6)
    ]
    brain = ScriptBrain(turns, tools=[spec("record", risk="write")])
    agent = make_agent(brain, extensions=[LedgerExtension(SQLiteLedgerStore(db))])
    script = {(f"llm:{n}",): response("x") for n in (0, 2, 4)}
    return LangGraphHost(
        Registry(agents={"test": agent}, run_step_budget=50),
        model=ScriptedModel(script, ExecutionLog(folder / "executions.log")),
        tools=Tools(),
        validator=JsonSchemaValidator(),
        database=db,
    )


async def main(folder: Path, mode: str, cap: float = 0.02) -> dict:
    host = build(folder)
    if mode == "start":
        status = await host.start("thread", "test", "task", max_cost_usd=cap)
    else:
        status = await host.resume("thread", {})
    assert isinstance(status, Finished)
    return status.result.model_dump(mode="json")


if __name__ == "__main__":
    cap = [float(sys.argv[3])] if len(sys.argv) > 3 else []
    result = asyncio.run(main(Path(sys.argv[1]), sys.argv[2], *cap))
    print(json.dumps({"result": result}))
