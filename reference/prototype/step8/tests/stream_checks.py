"""Checks that an AG-UI event stream is well-formed and complete. Used by both test files."""
import collections

from ag_ui.core import Event
from pydantic import TypeAdapter

EVENT = TypeAdapter(Event)


def check_stream(events: list[dict], expect_runs_finished: int, expect_dangling_runs: int = 0):
    for e in events:
        EVENT.validate_python(e)                                     # every event is valid AG-UI 1.0
    by = collections.defaultdict(list)
    for e in events:
        by[e["type"]].append(e)

    for kind in ("TOOL_CALL_ARGS", "TOOL_CALL_END", "TOOL_CALL_RESULT"):
        ids = [e["toolCallId"] for e in by[kind]]
        assert sorted(ids) == sorted(e["toolCallId"] for e in by["TOOL_CALL_START"]), f"{kind} mismatch"
        assert len(ids) == len(set(ids)), f"duplicate {kind}"
    for kind in ("TEXT_MESSAGE_CONTENT", "TEXT_MESSAGE_END"):
        assert sorted(e["messageId"] for e in by[kind]) == sorted(e["messageId"] for e in by["TEXT_MESSAGE_START"])

    started = {e["subagentRunId"] for e in by["SUBAGENT_STARTED"]}
    succeeded = [e["subagentRunId"] for e in by["SUBAGENT_FINISHED"] if e["outcome"]["type"] == "success"]
    assert sorted(started) == sorted(succeeded) and len(succeeded) == len(set(succeeded)), "sub-agent lifecycle"
    for e in by["SUBAGENT_STARTED"]:                       # each sub-agent is linked to the call that asked for it
        assert e["parentToolCallId"] in {x["toolCallId"] for x in by["TOOL_CALL_START"]}

    runs = [e["runId"] for e in by["RUN_STARTED"]]
    finished = [e["runId"] for e in by["RUN_FINISHED"]]
    assert len(finished) == expect_runs_finished, (len(finished), expect_runs_finished)
    assert len(set(runs) - set(finished)) == expect_dangling_runs, "runs killed mid-way leave RUN_STARTED only"
    assert by["RUN_FINISHED"][-1]["outcome"]["type"] == "success"
    return by
