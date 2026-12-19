"""Read pre-moveout databases through the shipped runtime (ADR 0158)."""

import json
from decimal import Decimal

import pytest

from kernel.agent import FailClosed, make_agent
from kernel.ports import ModelRequest
from ports.replay import ReplayModel
from runtimes.wiring import Backend
from tests.support import ScriptBrain, backends, run_module, spec
from tests.unit.kernel_compatibility import FIXTURES, restore

paired = pytest.mark.parametrize("tmp_stores", backends(None), indirect=True)
DRIVER = "tests.unit.kernel_compatibility"


@paired
@pytest.mark.parametrize("scenario", ["approval", "kept_charge", "spend"])
async def test_old_checkpoint_and_recordings_resume(tmp_path, tmp_stores, scenario):
    database = tmp_stores.database
    fixture = FIXTURES / f"{scenario}.{tmp_stores.backend}.jsonl"
    assert fixture.is_file(), f"Missing old-head capture: {fixture.name}"
    run_module(DRIVER, database, tmp_path, scenario, "init")
    expected = restore(database, fixture)
    assert (
        run_module(DRIVER, database, tmp_path, scenario, "inspect")
        == expected["before"]
    )
    resumed = run_module(
        DRIVER, database, tmp_path, scenario, "resume", json.dumps(expected["paused"])
    )
    if scenario in {"approval", "spend"}:
        # The tool loop records its v4 stamp alongside the original v3 stamp.
        # Compare against the frozen baseline with only that migration added.
        [(_, stamps)] = expected["after"]["stamps"]
        [original] = stamps
        assert original["state_version"] == 3
        stamps.append({**original, "state_version": 4})
    assert resumed == expected["after"]
    result = resumed["status"]["result"]
    if scenario == "approval":
        assert expected["paid_before"] == {"llm /llm:0": 1}
        assert [row["path"] for row in expected["before"]["recordings"]] == [
            ["llm:0"],
            ["tool:0.0"],
            ["tool:0.1"],
        ]
        assert resumed["execution_order"] == ["tool publish", "llm /llm:1"]
        assert result["answer"] == "Published."
        assert len(result["side_effects"]) == 1
    elif scenario == "kept_charge":
        assert expected["paid_before"] == {"llm /llm:0": 1, "llm /llm:2": 2}
        assert resumed["calls"] == {"llm /llm:4": 1, "tool record": 2}
        assert Decimal(result["usage"]["cost_usd"]) == Decimal("0.04")
        model = ReplayModel(Backend(database).recordings, resumed["status"]["run_id"])
        answer = await model.complete(ModelRequest(path=("llm:2",), messages=[]))
        assert answer.model_dump(mode="json")["lost"]["cost_usd"] == "0.01"
    else:
        assert expected["paid_before"] == {f"llm /llm:{n}": 1 for n in range(3)}
        assert expected["paused"]["requests"][0]["question_id"] == "llm:3/spend:1"
        assert resumed["calls"] == {"llm /llm:3": 1}
        assert Decimal(resumed["spent"]) == Decimal("0.04")


@paired
@pytest.mark.parametrize("accept", ["refuse", "accept"])
def test_old_checkpoint_without_stamp_fails_closed(tmp_path, tmp_stores, accept):
    database = tmp_stores.database
    run_module(DRIVER, database, tmp_path, "approval", "init")
    expected = restore(
        database, FIXTURES / f"approval.{tmp_stores.backend}.jsonl", without_stamps=True
    )
    result = run_module(
        DRIVER, database, tmp_path, "approval", accept, json.dumps(expected["paused"])
    )
    assert result == {
        "error": "Thread 'compat' has a run started before version stamps (K9):"
        " finish it on the code that started it",
        "calls": {},
    }


@paired
def test_old_spend_pause_requires_a_spend_guard(tmp_path, tmp_stores):
    database = tmp_stores.database
    run_module(DRIVER, database, tmp_path, "spend", "init")
    expected = restore(database, FIXTURES / f"spend.{tmp_stores.backend}.jsonl")
    refused = run_module(
        DRIVER, database, tmp_path, "spend", "no_spend", json.dumps(expected["paused"])
    )
    assert refused == {
        "error": "This run requires its spend limits to resume",
        "calls": {},
    }
    assert (
        run_module(DRIVER, database, tmp_path, "spend", "inspect") == expected["before"]
    )


@pytest.mark.parametrize(
    ("tool", "error"),
    [
        (spec(risk="write"), "requires a ledger"),
        (spec(risk="irreversible"), "requires a ledger"),
        (spec(requires_approval=True), "requires approvals"),
    ],
)
def test_required_tool_contracts_fail_closed(tool, error):
    with pytest.raises(FailClosed, match=error):
        make_agent(ScriptBrain(tools=[tool]))
