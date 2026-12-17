"""The row encodings both store backends share (contract/rows.py). Stored rows
depend on them, so these values are golden."""

from contract.rows import (
    json_text,
    recorded_decision,
    recorded_run,
    recording,
    scope_key,
    stamp_path,
)
from kernel.context import RunContext
from kernel.ids import RunScope

SCOPE = RunScope(thread_id="t", run_id="r", path=("agent:0.1", "llm:é"))


def test_a_scope_is_stored_as_thread_run_and_utf8_json_path():
    assert scope_key(SCOPE) == ("t", "r", '["agent:0.1", "llm:é"]')


def test_json_is_compact_and_keeps_unicode():
    assert json_text({"a": [1, "é"]}) == '{"a":[1,"é"]}'


def test_a_stamp_path_escapes_unicode_as_the_host_always_has():
    assert stamp_path(SCOPE) == '["agent:0.1", "llm:\\u00e9"]'


def test_rows_decode_to_their_records():
    row = ("t", '["llm:0"]', 2, "model", "h", '{"x":1}')
    assert recording("r", row).model_dump() == {
        "thread_id": "t",
        "run_id": "r",
        "path": ("llm:0",),
        "attempt": 2,
        "kind": "model",
        "request_hash": "h",
        "result": {"x": 1},
    }
    run = recorded_run("r", ("t", "lead", "task", None, None, None))  # none kept
    assert (run.max_cost_usd, run.context, run.previous) == (None, RunContext(), None)
    context = '{"user_id": "u42"}'
    assert recorded_run("r", ("t", "lead", "task", 1.0, context, None)).context == (
        RunContext(user_id="u42")
    )
    previous = '{"v":2,"messages":[]}'  # the state a continued run started from
    assert recorded_run("r", ("t", "lead", "task", None, None, previous)).previous == {
        "v": 2,
        "messages": [],
    }
    stale = recorded_decision("r", ("t", '["tool:0.0"]', "a1", "h", None, "Stale: x"))
    assert (stale.decision, stale.stale) == (None, "Stale: x")
