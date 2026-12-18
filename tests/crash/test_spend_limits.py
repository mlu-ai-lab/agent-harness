"""X20 (M3, #223): spend limits across real process kills (F8, K11, F9).

Each step is a fresh process running tests/spend_limits_scenario.py on LangGraph
over SQLite: four model calls under a user day limit that pauses the run once,
before the fourth, with a spend question. The kill points are listed there.
"""

from decimal import Decimal

from tests.spend_limits_scenario import ANSWER
from tests.support import ExecutionLog, run_module, stub_xfail

pytestmark = stub_xfail("#223")

MODULE = "tests.spend_limits_scenario"


def step(folder, mode, crash=None):
    result = run_module(MODULE, folder, mode, crash=crash)
    if result is not None and result.get("stub") == "NotImplementedError":
        raise NotImplementedError(result["message"])
    return result


def model_calls(folder):
    counts = ExecutionLog(folder / "executions.log").counts()
    return {line: n for line, n in counts.items() if line.startswith("llm ")}


def finish(folder, result):
    """Allow each spend question until the run finishes; the question ids asked."""
    asked = list(result["questions"])
    while result["questions"]:
        result = step(folder, "allow")
        asked += result["questions"]
    status = result["status"]
    assert "result" in status, status
    assert (status["result"]["status"], status["result"]["answer"]) == ("done", ANSWER)
    return result, asked


def uninterrupted(tmp_path):
    folder = tmp_path / "plain"
    result, asked = finish(folder, step(folder, "start"))
    return result, asked


def test_X20_a_kill_after_the_store_added_a_call_counts_it_once(tmp_path):
    folder = tmp_path / "a"
    assert step(folder, "start", crash="after_charge:llm:1") is None  # killed
    result = step(folder, "allow")  # a fresh process resumes the thread
    result, asked = finish(folder, result)
    spent = Decimal(result["spent"])
    run_cost = Decimal(str(result["status"]["result"]["usage"]["cost_usd"]))
    # The window holds each call once, plus the killed call's lost-call charge,
    # exactly as the run's own cost does (K11).
    assert spent == run_cost
    calls = model_calls(folder)
    assert calls["llm /llm:1"] == 2  # the call in flight ran again
    assert all(n == 1 for line, n in calls.items() if line != "llm /llm:1")
    assert len(set(asked)) == len(asked) == 1


def test_X20_a_kill_while_the_question_waits_asks_it_once(tmp_path):
    folder = tmp_path / "b"
    paused = step(folder, "start")
    assert paused["questions"] == ["llm:3/spend:1"]
    # The waiting process is gone; a fresh one answers the stored question.
    result, asked = finish(folder, paused)
    _, plain_asked = uninterrupted(tmp_path)
    assert asked == plain_asked == ["llm:3/spend:1"]
    assert Decimal(result["spent"]) == Decimal("0.04")
    assert set(model_calls(folder).values()) == {1}


def test_X20_a_kill_after_the_allowance_was_saved_applies_it_once(tmp_path):
    folder = tmp_path / "c"
    paused = step(folder, "start")
    assert step(folder, "allow", crash="after_allow") is None  # killed
    result = step(folder, "allow")  # the same answer again, in a fresh process
    result, asked = finish(folder, result)
    assert paused["questions"] == ["llm:3/spend:1"]
    assert asked == []  # the stored answer applied; nothing asked again
    plain, _ = uninterrupted(tmp_path)
    assert result["status"]["result"]["answer"] == plain["status"]["result"]["answer"]
    assert Decimal(result["spent"]) == Decimal(plain["spent"]) == Decimal("0.04")
    assert set(model_calls(folder).values()) == {1}
