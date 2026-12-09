import json
from collections import Counter, defaultdict

from tests.crash.test_investigation import approval, assert_answer
from tests.support import FakeService, run_process


def normalise_events(events, run_id):
    """Ignore pause-only lifecycle records, timestamps and the generated run id."""
    lifecycle = {"RUN_STARTED", "RUN_FINISHED", "SUBAGENT_STARTED"}
    kept = [
        e
        for e in events
        if e["type"] not in lifecycle
        and not (
            e["type"] == "SUBAGENT_FINISHED" and e["outcome"]["type"] == "suspended"
        )
    ]
    return [
        json.loads(json.dumps(e).replace(run_id, "run")) | {"timestamp": None}
        for e in kept
    ]


def event_view(events, run_id):
    """Every event once, and each agent's own events in order (ADR 0016).

    Sibling sub-agents run concurrently (invariant 4), so their streams may
    interleave differently on each runtime. One batch's results arrive in
    completion order, so a run of consecutive results compares as a multiset.
    """
    normalised = normalise_events(events, run_id)
    items = [json.dumps(e, sort_keys=True) for e in normalised]
    lanes = defaultdict(list)
    for item, e in zip(items, normalised, strict=True):
        lane = lanes[e.get("subagentRunId", "root")]
        if e["type"] != "TOOL_CALL_RESULT":
            lane.append(item)
        elif lane and isinstance(lane[-1], Counter):
            lane[-1][item] += 1
        else:
            lane.append(Counter([item]))
    return Counter(items), dict(lanes)


def test_R1_plain_and_durable_runtime_contract(tmp_path, stream_checker):
    outputs = []
    for runtime in ("plain", "langgraph"):
        folder = tmp_path / runtime
        folder.mkdir()
        run_process(folder, "init", runtime=runtime)
        _, result = run_process(folder, "start", runtime=runtime)
        if runtime == "langgraph":
            approval(result)
            _, result = run_process(folder, "approve", runtime=runtime)
        assert_answer(result)
        stream_checker(result["events"], finished=1 if runtime == "plain" else 2)
        records = result["observer"]
        paths = {
            tuple(r["ctx"]["path"]) for r in records if r["kind"] == "effect_started"
        }
        actions = sorted(
            campaign for _, campaign in FakeService(folder / "service.sqlite").actions()
        )
        outputs.append(
            (
                result["status"]["result"],
                paths,
                actions,
                event_view(result["events"], result["status"]["run_id"]),
            )
        )
    assert outputs[0] == outputs[1]
