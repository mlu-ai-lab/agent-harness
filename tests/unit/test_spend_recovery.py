"""Exercise the shared spend and cap settlement across process loss and UTC rollover."""

import asyncio
import json
import sys
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from agents.toolloop import ToolLoopBrain
from contract.fence import StaleFence, fenced
from contract.spend import SpendCall
from features.spend import SpendLimits
from kernel.effects import Choice, Usage
from kernel.ids import RunScope
from ports.jsonschema import JsonSchemaValidator
from runtimes.wiring import Backend
from tests.harness import host
from tests.spend_limits_scenario import (
    ALICE,
    ANSWER,
    LIMIT,
    TALLY,
    THREAD,
    CrashingGuard,
    script,
)
from tests.support import (
    PRICE,
    ExecutionLog,
    ScriptedModel,
    Tools,
    backends,
    run_module,
)
from tests.workers import FakeClock


@pytest.mark.crash
@pytest.mark.parametrize("tmp_stores", backends(None), indirect=True)
def test_capped_spend_recovers_allowance_and_charge_in_their_original_periods(
    tmp_path, tmp_stores
):
    database = tmp_stores.database
    midnight = datetime(2027, 1, 1, tzinfo=UTC).timestamp()
    clock = FakeClock(tmp_path / "clock", midnight - 1)
    driver = "tests.unit.test_spend_recovery"

    paused = run_module(driver, tmp_path, database, "start")
    [question] = paused["requests"]
    assert question["question_id"] == "llm:3/spend:1"

    clock.set(midnight)
    answer = (driver, tmp_path, database, question["question_id"])
    assert run_module(*answer, crash="after_allow") is None
    assert run_module(*answer, crash="after_charge:llm:3") is None

    clock.days(1)
    done = run_module(*answer)
    assert done["run_id"] == paused["run_id"]
    result = done["result"]
    assert (result["status"], result["answer"]) == ("done", ANSWER)
    assert Decimal(result["usage"]["cost_usd"]) == 5 * PRICE

    backend = Backend(database)
    store = backend.spend
    scope = RunScope(thread_id=THREAD, run_id=done["run_id"], path=("llm:3",))
    old = tmp_stores.lock.acquire(THREAD)
    tmp_stores.lock.release(old)
    current = tmp_stores.lock.acquire(THREAD)
    guard = SpendLimits([LIMIT], store, clock=clock)
    try:
        with fenced(old):
            with pytest.raises(StaleFence):
                backend.marks.spend_calls(scope, [SpendCall(at=clock())])
            with pytest.raises(StaleFence):
                asyncio.run(
                    guard.charge(scope, ALICE, Usage(cost_usd=PRICE), attempt=3)
                )
            with pytest.raises(StaleFence):
                asyncio.run(guard.allow("stale", ALICE, "user:day", PRICE))
        with fenced(current):
            assert [call.at for call in backend.marks.spend_calls(scope, None)] == [
                midnight,
                clock(),
            ]
    finally:
        tmp_stores.lock.release(current)

    days = {
        json.dumps(
            ["user:day", ALICE.tenant_id, ALICE.user_id, day], separators=(",", ":")
        ): calls
        for day, calls in (("2026-12-31", 3), ("2027-01-01", 1), ("2027-01-02", 1))
    }
    allowances = ["allow:" + key for key in days]
    totals = asyncio.run(store.get_many([*days, *allowances]))
    for key, count in days.items():
        assert totals[key].usd == count * PRICE
        assert totals[key].requests == count
    assert [totals[key].usd for key in allowances] == [LIMIT.usd / 2, 0, 0]
    calls = ExecutionLog(tmp_path / "executions.log").counts()
    assert [calls[f"llm /llm:{i}"] for i in range(4)] == [1, 1, 1, 2]


async def step(folder: Path, database: str, action: str):
    guard = CrashingGuard(
        SpendLimits([LIMIT], Backend(database).spend, clock=FakeClock(folder / "clock"))
    )
    runtime = host(
        folder,
        [ToolLoopBrain("lead", "Tally.", [TALLY])],
        runtime="langgraph",
        model=ScriptedModel(script(), ExecutionLog(folder / "executions.log")),
        tools=Tools("ok"),
        database=database,
        max_cost_usd=float(6 * PRICE),
        validator=JsonSchemaValidator(),
        spend=guard,
    )
    if action == "start":
        return await runtime.start(THREAD, "lead", "Tally.", context=ALICE)
    return await runtime.resume(
        THREAD, {action: Choice(option_id="allow", answerer="test")}
    )


if __name__ == "__main__":
    folder, database, action = sys.argv[1:]
    print(asyncio.run(step(Path(folder), database, action)).model_dump_json())
