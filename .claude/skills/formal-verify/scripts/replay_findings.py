"""Replay the open findings' TLC paths against the real code (SKILL.md, Findings).

    uv run python .claude/skills/formal-verify/scripts/replay_findings.py

Two `ToolStep.run` calls with the same scope (so the same idempotency key) and a
real `SQLiteLedgerStore` stand for two live executions of one durable step. The
fake tool waits on events so the store operations happen in TLC's order. Exit 0
means every finding still reproduces; 1 means one no longer does (update SKILL.md).
"""

import asyncio
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[4]))

from contract.ledger import LedgerExtension
from contract.sqlite import SQLiteLedgerStore
from kernel.effects import CallTool, ToolCall, ToolFailure, ToolSpec
from kernel.ids import RunScope, idempotency_key
from kernel.steps import ToolStep

SCOPE = RunScope(thread_id="thread", run_id="run", path=("tool:0.0",))
EFFECT = CallTool(
    effect_id="tool:0.0", call=ToolCall(id="c", name="send_email", args={})
)
SPEC = ToolSpec(
    name="send_email", description="", input_schema={}, risk="write", idempotent=True
)


async def retryable_then_sent(store: SQLiteLedgerStore) -> dict:
    """RetryableMeansNothingSent: StepStarts(1) → StepStarts(2) → Get(1) → Start(1)
    → Send(1) → Get(2) → Clear(1) → Save(1) → Send(2)."""
    in_tool, read, first_returned = asyncio.Event(), asyncio.Event(), asyncio.Event()
    reached = []

    class Tool:
        async def run(self, call, ctx):
            if not in_tool.is_set():  # execution 1, holding a fresh claim
                in_tool.set()
                await read.wait()
                raise ToolFailure("retryable", "connection refused", nothing_sent=True)
            read.set()  # execution 2 has read `started` and is sending
            await first_returned.wait()
            reached.append(ctx.idempotency_key)
            return {"receipt": "sent by execution 2"}

    step = ToolStep(Tool(), [LedgerExtension(store)])

    async def first():
        result = await step.run(EFFECT, SCOPE, SPEC, 1)
        first_returned.set()
        return result

    async def second():
        await in_tool.wait()
        return await step.run(EFFECT, SCOPE, SPEC, 2)

    saved, other = await asyncio.gather(first(), second())
    return {
        "brain folds (execution 1, saved first)": saved.error_kind,
        "requests that reached the service": len(reached),
        "execution 2 returned": other.status,
        "ledger row": store.get(idempotency_key(SCOPE)),
        "reproduces": saved.error_kind == "retryable" and len(reached) == 1,
    }


async def brain_sees_other_result(store: SQLiteLedgerStore) -> dict:
    """BrainSeesLedger: StepStarts(1) → Get(1) → StepStarts(2) → Start(1) → Send(1)
    → Get(2) → Finish(1) → Send(2) → Finish(2) → Save(2)."""
    in_tool, second_in_tool, first_returned = (asyncio.Event() for _ in range(3))

    class Tool:
        async def run(self, call, ctx):
            if not in_tool.is_set():  # execution 1
                in_tool.set()
                await second_in_tool.wait()
                return {"receipt": "sent by execution 1"}
            second_in_tool.set()  # execution 2 read `started`
            await first_returned.wait()
            raise ToolFailure("permanent", "service rejected the duplicate")

    step = ToolStep(Tool(), [LedgerExtension(store)])

    async def first():  # finishes the row, then crashes before the runtime saves
        result = await step.run(EFFECT, SCOPE, SPEC, 1)
        first_returned.set()
        return result

    async def second():
        await in_tool.wait()
        return await step.run(EFFECT, SCOPE, SPEC, 2)

    _, saved = await asyncio.gather(first(), second())
    row = store.get(idempotency_key(SCOPE))
    return {
        "brain folds (execution 2, saved first)": saved.error_kind,
        "ledger row": row,
        "reproduces": saved.error_kind == "permanent"
        and row is not None
        and row.result is not None
        and row.result.status == "ok",
    }


async def main() -> int:
    reproduced = True
    for scenario in (retryable_then_sent, brain_sees_other_result):
        with tempfile.TemporaryDirectory() as tmp:
            outcome = await scenario(SQLiteLedgerStore(Path(tmp) / "ledger.sqlite"))
        print(scenario.__name__)
        for key, value in outcome.items():
            print(f"  {key}: {value}")
        reproduced &= outcome["reproduces"]
    return 0 if reproduced else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
