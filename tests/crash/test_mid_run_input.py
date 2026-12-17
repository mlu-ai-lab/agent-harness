"""X18 (M2a, #177): kills around a steer and a cancel (K10, C1, C6, ADR 0084).

Each step is a fresh process running tests/inbox_scenario.py on LangGraph, on
SQLite and on Postgres; the kill points are listed there. "No model call ran
twice" is read from the execution log every process appends to.
"""

import json
from collections import Counter

import pytest

from kernel.agent import CANCELLED
from tests.inbox_scenario import STEER
from tests.support import ExecutionLog, backends, run_module, stub_xfail


def x18(folder, case, mode, database, crash=None):
    """One scenario step: its result, or None when the kill came (exit 9)."""
    args = [folder, case, mode, *([] if database is None else [database])]
    result = run_module("tests.inbox_scenario", *args, crash=crash)
    if result is not None and result.get("stub") == "NotImplementedError":
        raise NotImplementedError(result["message"])
    return result


def database_of(tmp_stores):
    return tmp_stores.database if tmp_stores.backend == "postgres" else None


def lines(folder, prefix):
    counts = ExecutionLog(folder / "executions.log").counts()
    return Counter({k: n for k, n in counts.items() if k.startswith(prefix)})


def views(folder):
    path = folder / "model.jsonl"
    entries = (
        [json.loads(line) for line in path.read_text().splitlines()]
        if path.exists()
        else []
    )
    return {tuple(e["path"]): e["text"] for e in entries}, entries


def finished(result):
    status = result["status"]
    assert "result" in status, status  # Finished, not Paused
    return status["result"]


@stub_xfail("#177")
@pytest.mark.parametrize("tmp_stores", backends(None), indirect=True)
@pytest.mark.parametrize("crash", ["x18.after_steer", "before_llm:/llm:1"])
def test_X18_a_steer_reaches_the_model_exactly_once_across_a_kill(
    tmp_path, tmp_stores, crash
):
    database = database_of(tmp_stores)
    assert x18(tmp_path, "steer", "start", database, crash=crash) is None
    result = finished(x18(tmp_path, "steer", "resume", database))
    assert (result["status"], result["answer"]) == ("done", "report ready")
    by_path, entries = views(tmp_path)
    assert STEER not in by_path[("llm:0",)]
    assert by_path[("llm:1",)].count(STEER) == 1
    assert [e["path"] for e in entries] == [["llm:0"], ["llm:1"]], "one view per call"
    assert set(lines(tmp_path, "llm ").values()) == {1}, "no model call ran twice"


@stub_xfail("#177")
@pytest.mark.parametrize("tmp_stores", backends(None), indirect=True)
def test_X18_a_cancel_saved_mid_tool_settles_the_call_as_c1_does(tmp_path, tmp_stores):
    database = database_of(tmp_stores)
    assert x18(tmp_path, "cancel", "start", database, crash="x18.after_cancel") is None
    result = x18(tmp_path, "cancel", "resume", database)
    outcome = finished(result)
    assert (outcome["status"], outcome["error"]) == ("stopped", CANCELLED)
    # Not idempotent: the killed call isn't sent again; its outcome is unknown.
    assert sum(lines(tmp_path, "tool send ").values()) == 1
    assert [(e["tool"], e["status"]) for e in result["side_effects"]] == [
        ("send", "unknown_outcome")
    ]
    assert list(views(tmp_path)[0]) == [("llm:0",)], "no model call after the cancel"
    assert set(lines(tmp_path, "llm ").values()) == {1}


@stub_xfail("#177")
@pytest.mark.parametrize("tmp_stores", backends(None), indirect=True)
def test_X18_a_cancel_saved_mid_idempotent_tool_retries_it_with_the_same_key(
    tmp_path, tmp_stores
):
    database = database_of(tmp_stores)
    case = "cancel-idempotent"
    assert x18(tmp_path, case, "start", database, crash="x18.after_cancel") is None
    result = x18(tmp_path, case, "resume", database)
    outcome = finished(result)
    assert (outcome["status"], outcome["error"]) == ("stopped", CANCELLED)
    sent = lines(tmp_path, "tool send_again ")
    assert list(sent.values()) == [2], "the same key again, twice in all"
    assert [(e["tool"], e["status"]) for e in result["side_effects"]] == [
        ("send_again", "done")
    ]
    assert list(views(tmp_path)[0]) == [("llm:0",)]
    assert set(lines(tmp_path, "llm ").values()) == {1}
