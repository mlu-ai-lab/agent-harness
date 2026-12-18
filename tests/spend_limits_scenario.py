"""X20 (M3, #223): spend limits across kills, one step per fresh process.

    python -m tests.spend_limits_scenario <folder> <start|allow> [database]

The lead tallies three times and answers: four model calls at PRICE each, under
a user day limit of $0.03 (ceiling $0.06, allowance $0.015), so the run pauses
once, before its fourth call, with a spend question. `allow` answers every open
spend question "allow" (none after a kill mid-step). The run is on LangGraph over `<folder>/harness.sqlite`,
its spend windows in the same file; every model call is logged to
`<folder>/executions.log`.

Kills come from `CRASH_AT` in test doubles only (`CrashingGuard`, which wraps
the real `SpendLimits`): `after_charge:<path>` right after the store added a
model call's cost (before the step's result was saved), and `after_allow` right
after the allowance was saved (before the run went on). Each step prints one
JSON line: the status, the spend question ids it holds and the window's total.
"""

import asyncio
import json
import sys
from decimal import Decimal
from pathlib import Path

from agents.toolloop import ToolLoopBrain
from contract.spend import SpendLimit
from kernel.context import RunContext
from kernel.effects import Choice, Question
from kernel.ports import Paused
from tests.harness import approval_host
from tests.support import (
    ExecutionLog,
    ScriptedModel,
    Tools,
    crash_at,
    final,
    response,
    spec,
)

THREAD = "x20"
ALICE = RunContext(user_id="alice", tenant_id="acme")
LIMIT = SpendLimit(scope="user", window="day", usd=Decimal("0.03"))
TALLY = spec("tally")
ANSWER = "tallied three times"


class CrashingGuard:
    """The real guard, with kill points after its writes (invariant 18 holds: it
    exits the process, it raises nothing into the run)."""

    def __init__(self, inner):
        self.inner = inner

    async def check(self, scope, context):
        return await self.inner.check(scope, context)

    async def charge(self, scope, context, cost, *, attempt):
        await self.inner.charge(scope, context, cost, attempt=attempt)
        crash_at("after_charge:" + "/".join(scope.path))

    async def allow(self, question_id, context, window, usd):
        await self.inner.allow(question_id, context, window, usd)
        crash_at("after_allow")

    async def spent(self, context, window):
        return await self.inner.spent(context, window)


def script():
    steps = {
        (f"llm:{i}",): response(calls=[(f"call_{i}", "tally", {"value": str(i)})])
        for i in range(3)
    }
    steps[("llm:3",)] = final(ANSWER)
    return steps


def build(folder: Path, database: str | None = None):
    from features.spend import SpendLimits
    from runtimes.wiring import Backend

    guard = CrashingGuard(
        SpendLimits([LIMIT], Backend(database or folder / "harness.sqlite").spend)
    )
    host = approval_host(
        database or folder,
        [ToolLoopBrain("lead", "Tally.", [TALLY])],
        model=ScriptedModel(script(), ExecutionLog(folder / "executions.log")),
        tools=Tools("ok"),
        spend=guard,
    )
    return host, guard


async def step(folder: Path, mode: str, database: str | None = None) -> dict:
    folder.mkdir(parents=True, exist_ok=True)
    try:
        host, guard = build(folder, database)
        if mode == "start":
            status = await host.start(THREAD, "lead", "Tally.", context=ALICE)
        else:
            # After a kill mid-step nothing was saved: resume with no answers.
            saved = folder / "status.json"
            paused = (
                Paused.model_validate_json(saved.read_text())
                if saved.exists()
                else None
            )
            answers = {
                r.question_id: Choice(option_id="allow", answerer="Mi")
                for r in (paused.requests if paused else [])
                if isinstance(r, Question)
            }
            status = await host.resume(THREAD, answers)
    except NotImplementedError as stub:
        return {"stub": "NotImplementedError", "message": str(stub)}
    (folder / "status.json").write_text(status.model_dump_json())
    questions = (
        [r.question_id for r in status.requests if isinstance(r, Question)]
        if isinstance(status, Paused)
        else []
    )
    spent = await guard.spent(ALICE, "user:day")
    return {
        "status": status.model_dump(mode="json"),
        "questions": questions,
        "spent": str(spent),
    }


if __name__ == "__main__":
    folder, mode, *database = sys.argv[1:]
    print(json.dumps(asyncio.run(step(Path(folder), mode, *database))))
