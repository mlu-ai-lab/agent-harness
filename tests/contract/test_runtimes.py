import pytest

from tests.crash.test_investigation import approval, assert_answer
from tests.support import FakeService, run_process


def normalise_events(events):
    """Ignore pause-only lifecycle records and runtime-generated identities."""
    lifecycle = {"RUN_STARTED", "RUN_FINISHED", "SUBAGENT_STARTED"}
    filtered = [
        e
        for e in events
        if e["type"] not in lifecycle
        and not (
            e["type"] == "SUBAGENT_FINISHED" and e["outcome"]["type"] == "suspended"
        )
    ]
    # Assign identities by first occurrence, preserving all relationships.
    identities = {}
    identity_fields = {
        "threadId",
        "runId",
        "subagentRunId",
        "parentRunId",
        "messageId",
        "toolCallId",
        "parentToolCallId",
    }

    def walk(value):
        if isinstance(value, list):
            return [walk(v) for v in value]
        if isinstance(value, dict):
            return {
                k: (
                    identities.setdefault(str(v), f"id{len(identities)}")
                    if k in identity_fields
                    else walk(v)
                )
                for k, v in value.items()
                if k not in {"timestamp"}
            }
        return value

    return [walk(e) for e in filtered]


@pytest.mark.xfail(strict=True, reason="#12", raises=NotImplementedError)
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
        actions = [
            campaign for _, campaign in FakeService(folder / "service.sqlite").actions()
        ]
        outputs.append(
            (
                result["status"]["result"],
                paths,
                actions,
                normalise_events(result["events"]),
            )
        )
    assert outputs[0] == outputs[1]
