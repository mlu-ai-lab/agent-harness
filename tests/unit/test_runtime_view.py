"""R1's event comparison: siblings may interleave, nothing else may change (ADR 0016)."""

from tests.contract.test_runtimes import event_view

PLAIN, DURABLE = "11111111-plain", "22222222-durable"
ANALYST, FIXER = "agent:0.0", "agent:0.1"


def event(run, kind, call, agent=None, **fields):
    record = {"type": kind, "timestamp": 1, **fields}
    if kind.startswith("TOOL_CALL"):
        record["toolCallId"] = f"{run}/{call}"
    else:
        record["messageId"] = f"{run}/{call}"
    if agent:
        record["subagentRunId"] = f"{run}/{agent}"
    return record


def call(run, path, agent=None):
    return [
        event(run, kind, path, agent)
        for kind in ("TOOL_CALL_START", "TOOL_CALL_ARGS", "TOOL_CALL_END")
    ]


def result(run, path, agent=None):
    return event(run, "TOOL_CALL_RESULT", path, agent, content=path)


def text(run, path, agent=None):
    return [
        event(run, kind, path, agent)
        for kind in ("TEXT_MESSAGE_START", "TEXT_MESSAGE_CONTENT", "TEXT_MESSAGE_END")
    ]


def lifecycle(run, kind, agent, outcome=None):
    record = {"type": kind, "subagentRunId": f"{run}/{agent}"}
    return record | ({"outcome": {"type": outcome}} if outcome else {})


def run_event(run, kind, segment):
    return {"type": kind, "threadId": "t", "runId": f"{run}.{segment}"}


def plain(r=PLAIN):
    """The fixer's human answers inline, so its events interleave the analyst's."""
    return [
        run_event(r, "RUN_STARTED", 0),
        *call(r, ANALYST),
        *call(r, FIXER),
        *call(r, "tool:0.2"),
        lifecycle(r, "SUBAGENT_STARTED", ANALYST),
        event(r, "CUSTOM", "pins", ANALYST, name="skills_pinned"),
        lifecycle(r, "SUBAGENT_STARTED", FIXER),
        result(r, "tool:0.2"),
        *call(r, f"{ANALYST}/tool:0.0", ANALYST),
        *call(r, f"{FIXER}/tool:0.0", FIXER),
        result(r, f"{ANALYST}/tool:0.0", ANALYST),
        result(r, f"{FIXER}/tool:0.0", FIXER),
        *call(r, f"{ANALYST}/tool:1.0", ANALYST),
        *text(r, f"{FIXER}/llm:1", FIXER),
        lifecycle(r, "SUBAGENT_FINISHED", FIXER, "success"),
        result(r, FIXER),
        result(r, f"{ANALYST}/tool:1.0", ANALYST),
        *text(r, f"{ANALYST}/llm:2", ANALYST),
        lifecycle(r, "SUBAGENT_FINISHED", ANALYST, "success"),
        result(r, ANALYST),
        *text(r, "llm:1"),
        run_event(r, "RUN_FINISHED", 0),
    ]


def durable(r=DURABLE):
    """Other scheduling, and the fixer pauses for its approval in a new segment."""
    return [
        run_event(r, "RUN_STARTED", 0),
        *call(r, ANALYST),
        *call(r, FIXER),
        *call(r, "tool:0.2"),
        lifecycle(r, "SUBAGENT_STARTED", ANALYST),
        lifecycle(r, "SUBAGENT_STARTED", FIXER),
        result(r, "tool:0.2"),
        event(r, "CUSTOM", "pins", ANALYST, name="skills_pinned"),
        *call(r, f"{ANALYST}/tool:0.0", ANALYST),
        *call(r, f"{FIXER}/tool:0.0", FIXER),
        result(r, f"{ANALYST}/tool:0.0", ANALYST),
        lifecycle(r, "SUBAGENT_FINISHED", FIXER, "suspended"),
        *call(r, f"{ANALYST}/tool:1.0", ANALYST),
        result(r, f"{ANALYST}/tool:1.0", ANALYST),
        *text(r, f"{ANALYST}/llm:2", ANALYST),
        lifecycle(r, "SUBAGENT_FINISHED", ANALYST, "success"),
        result(r, ANALYST),
        run_event(r, "RUN_FINISHED", 0),
        run_event(r, "RUN_STARTED", 1),
        lifecycle(r, "SUBAGENT_STARTED", FIXER),
        result(r, f"{FIXER}/tool:0.0", FIXER),
        *text(r, f"{FIXER}/llm:1", FIXER),
        lifecycle(r, "SUBAGENT_FINISHED", FIXER, "success"),
        result(r, FIXER),
        *text(r, "llm:1"),
        run_event(r, "RUN_FINISHED", 1),
    ]


def index(events, kind, path):
    return next(
        i
        for i, e in enumerate(events)
        if e["type"] == kind
        and e.get("toolCallId", e.get("messageId")).split("/", 1)[1] == path
    )


def test_sibling_interleaving_and_pause_boundaries_are_not_compared():
    assert event_view(plain(), PLAIN) == event_view(durable(), DURABLE)


def test_a_dropped_event_fails():
    events = durable()
    del events[index(events, "TOOL_CALL_RESULT", f"{ANALYST}/tool:1.0")]
    assert event_view(plain(), PLAIN) != event_view(events, DURABLE)


def test_a_duplicated_event_fails():
    for kind, path in [
        ("TOOL_CALL_RESULT", FIXER),
        ("TEXT_MESSAGE_CONTENT", f"{ANALYST}/llm:2"),
    ]:
        events = durable()
        events.append(events[index(events, kind, path)])
        assert event_view(plain(), PLAIN) != event_view(events, DURABLE), kind


def test_a_reordered_pair_within_one_agent_fails():
    for first, second in [
        ("TOOL_CALL_ARGS", "TOOL_CALL_END"),
        ("TOOL_CALL_RESULT", "TOOL_CALL_START"),
    ]:
        events = durable()
        path = f"{ANALYST}/tool:1.0"
        i, j = index(events, first, path), index(events, second, path)
        events[i], events[j] = events[j], events[i]
        assert event_view(plain(), PLAIN) != event_view(events, DURABLE), first


def test_one_batch_results_compare_in_any_order():
    events = plain()
    i, j = (
        index(events, "TOOL_CALL_RESULT", FIXER),
        index(events, "TOOL_CALL_RESULT", ANALYST),
    )
    events[i], events[j] = events[j], events[i]
    assert event_view(plain(), PLAIN) == event_view(events, PLAIN)


def test_a_result_moved_past_the_agents_next_turn_fails():
    events = plain()
    moved = events.pop(index(events, "TOOL_CALL_RESULT", "tool:0.2"))
    events.insert(index(events, "TEXT_MESSAGE_START", "llm:1") + 1, moved)
    assert event_view(plain(), PLAIN) != event_view(events, PLAIN)


def test_payloads_are_compared():
    events = durable()
    events[index(events, "TOOL_CALL_RESULT", ANALYST)]["content"] = "other"
    assert event_view(plain(), PLAIN) != event_view(events, DURABLE)
