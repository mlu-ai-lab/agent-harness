"""U47 and X11 (#146, ADR 0065): the spend a paused run reports.

A lead makes one model call, then delegates to two parallel children: `fast`
finishes after two model calls, `gated` makes one and asks for approval. With
`asks=2`, `gated` asks again after its second call, so the run pauses twice.
Every model call costs CALL.

    python -m tests.spend_scenario <folder> <start|approve|resume> <asks> <cap|-> [database]

Each step prints one JSON line, the run's status; the run's thread is named
after the folder, so two folders can share one Postgres schema. `approve` approves every
request of the status the previous step saved; `resume` resumes with no
answers. `CRASH_AT=after_llm:/<path>` kills the process right after the model
served the call at that path, so its result is lost (X11).
"""

import asyncio
import json
import sys
from decimal import Decimal
from pathlib import Path

from agents.toolloop import ToolLoopBrain, delegate_spec
from kernel.effects import Decision
from kernel.ports import Paused, Usage
from tests.harness import approval_host
from tests.support import (
    ExecutionLog,
    ScriptedModel,
    Tools,
    backend_stores,
    response,
    spec,
)

# Distinct figures, so a sum of them is never a figure some step saved.
CALL = Usage(
    input=1111, output=222, cache_read=33, cache_write=4, cost_usd=Decimal("0.0101")
)
UNPRICED = Usage(input=1111, output=222)
THREAD = "spend"
TASK = "Count, then publish."
SHOUT = spec("shout")
PUBLISH = spec("publish", requires_approval=True)


def calls(n, usage=CALL):
    """What `n` model calls at `usage` each spend."""
    return sum([usage] * n, Usage())


def brains():
    lead = ToolLoopBrain(
        "lead",
        "Delegate.",
        [
            delegate_spec("ask_fast", "Counts."),
            delegate_spec("ask_gated", "Publishes."),
        ],
        delegates={"ask_fast": "fast", "ask_gated": "gated"},
    )
    return [
        lead,
        ToolLoopBrain("fast", "Count.", [SHOUT]),
        ToolLoopBrain("gated", "Publish.", [PUBLISH]),
    ]


def script(asks=1, usage=CALL):
    def reply(*called):
        return response(calls=called, usage=usage)

    def final(answer):
        return reply(("call_0", "final_answer", {"answer": answer}))

    gated = [reply(("call_0", "publish", {"value": f"v{n}"})) for n in range(asks)]
    return {
        ("llm:0",): reply(
            ("call_0", "ask_fast", {"task": "count"}),
            ("call_1", "ask_gated", {"task": "publish"}),
        ),
        ("agent:0.0", "llm:0"): reply(("call_0", "shout", {"value": "hi"})),
        ("agent:0.0", "llm:1"): final("counted"),
        **{("agent:0.1", f"llm:{n}"): call for n, call in enumerate(gated)},
        ("agent:0.1", f"llm:{asks}"): final("published"),
        ("llm:1",): final("done"),
    }


def build(root, *, asks=1, usage=CALL, database=None, model=None):
    """The scenario's LangGraph host on `root`'s SQLite file or `database`."""
    root = Path(root)
    stores = backend_stores(root, database)
    log = ExecutionLog(root / "executions.log")
    return approval_host(
        str(stores.database) if stores.backend == "postgres" else root,
        brains(),
        model=model or ScriptedModel(script(asks, usage), log),
        tools=Tools("ok"),
    )


def approvals(paused):
    """Mi's approval of every request `paused` holds."""
    return {
        r.approval_id: Decision(approved=True, args_hash=r.args_hash, approver="Mi")
        for r in paused.requests
    }


async def step(root, mode, asks, cap, database=None):
    Path(root).mkdir(parents=True, exist_ok=True)
    host = build(root, asks=asks, database=database)
    saved, thread = Path(root) / "status.json", Path(root).name
    if mode == "start":
        status = await host.start(thread, "lead", TASK, max_cost_usd=cap)
    elif mode == "approve":
        paused = Paused.model_validate_json(saved.read_text())
        status = await host.resume(thread, approvals(paused))
    else:
        status = await host.resume(thread, {})
    saved.write_text(status.model_dump_json())
    return status.model_dump(mode="json")


if __name__ == "__main__":
    folder, mode, asks, cap, *database = sys.argv[1:]
    status = asyncio.run(
        step(
            Path(folder),
            mode,
            int(asks),
            None if cap == "-" else float(cap),
            *database,
        )
    )
    print(json.dumps(status))
