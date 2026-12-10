"""X8 (M1b): traces stay correct across kills, on SQLite and Postgres (P4).

X1 and X3 run with the OpenTelemetry adapter (scenario `traced`); each process
appends every span it ends to spans.jsonl, so spans survive the kills, and
reports the spans it started and never ended.
"""

import pytest

from tests.crash.test_investigation import assert_answer
from tests.support import backends, read_spans

pytestmark = pytest.mark.parametrize(
    "tmp_stores", backends("#101", sqlite="#101"), indirect=True
)
QUERY_1 = ["agent:0.0", "tool:1.0"]
QUERY_2 = ["agent:0.0", "tool:2.0"]  # in flight at the X1 kill
PAUSE = ["agent:0.1", "tool:0.0"]  # committed at the X3 kill


def check_trace(spans):
    """One trace; every parent was exported; agent and tool spans never repeat."""
    assert spans
    assert len({s["trace_id"] for s in spans}) == 1
    ids = {s["span_id"] for s in spans}
    roots = [s for s in spans if s["parent_id"] is None]
    assert [r["name"] for r in roots] == ["invoke_agent investigator"]
    assert all(s["parent_id"] in ids for s in spans if s["parent_id"] is not None)
    steps = [
        (
            s["name"],
            tuple(s["attributes"]["harness.effect_path"]),
            s["attributes"].get("harness.attempt"),
        )
        for s in spans
        if s["name"].startswith(("invoke_agent ", "execute_tool "))
    ]
    assert len(steps) == len(set(steps)), "a replayed step emitted a span again"
    return {s["span_id"]: s for s in spans}


def tool_spans(spans, path):
    return [
        s
        for s in spans
        if s["name"].startswith("execute_tool ")
        and s["attributes"]["harness.effect_path"] == path
    ]


def test_X8_traces_across_the_X1_kill(tmp_path, crash_runner):
    crash_runner("init")
    assert crash_runner("start", crash="analyst.query2", scenario="traced")[0] == 9
    _, paused = crash_runner("resume", scenario="traced")
    assert paused["open_spans"] == []  # the pause leaves no span open
    _, done = crash_runner("approve", scenario="traced")
    assert_answer(done)
    assert done["open_spans"] == []
    spans = read_spans(tmp_path / "spans.jsonl")
    by_id = check_trace(spans)
    [first] = tool_spans(spans, QUERY_1)
    assert first["attributes"]["harness.attempt"] == 1  # finished before the kill
    [again] = tool_spans(spans, QUERY_2)
    assert again["attributes"]["harness.attempt"] == 2  # the killed attempt re-ran
    analyst = by_id[again["parent_id"]]
    assert analyst["name"] == "invoke_agent analyst"
    assert first["parent_id"] == analyst["span_id"]
    assert by_id[analyst["parent_id"]]["name"] == "invoke_agent investigator"


def test_X8_traces_across_the_X3_kills(tmp_path, crash_runner):
    crash_runner("init")
    assert crash_runner("start", crash="analyst.query2", scenario="traced")[0] == 9
    _, paused = crash_runner("resume", scenario="traced")
    assert paused["open_spans"] == []
    code, _ = crash_runner("approve", crash="fixer.after_commit", scenario="traced")
    assert code == 9
    _, done = crash_runner("resume", scenario="traced")
    assert_answer(done)
    spans = read_spans(tmp_path / "spans.jsonl")
    by_id = check_trace(spans)
    [paused_campaign] = tool_spans(spans, PAUSE)
    assert paused_campaign["attributes"]["harness.attempt"] == 2
    assert by_id[paused_campaign["parent_id"]]["name"] == "invoke_agent fixer"
