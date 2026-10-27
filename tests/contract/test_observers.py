import pytest

from kernel.effects import CallLLM
from ports.recording_observer import RecordingObserver
from tests.harness import host
from tests.support import ScriptBrain, ScriptedModel, call, response, spec


class BrokenObserver:
    def __getattr__(self, name):
        def fail(*args):
            raise RuntimeError("observer must not affect execution")

        return fail


@pytest.mark.xfail(strict=True, reason="#10", raises=NotImplementedError)
async def test_O1_callbacks_are_ordered_and_failures_do_not_act(tmp_path):
    outcomes = []
    for broken in (False, True):
        root = tmp_path / str(broken)
        root.mkdir()
        observer = RecordingObserver()
        brain = ScriptBrain(
            [[CallLLM(effect_id="llm:0", messages=[])], [call()]],
            tools=[spec(requires_approval=True)],
        )
        model = ScriptedModel({("llm:0",): response("text")})
        h = host(
            root,
            [brain],
            model=model,
            observers=[observer, *([BrokenObserver()] if broken else [])],
        )
        result = await h.start("t", "test", "task")
        outcomes.append(result.result)
        records = observer.records
        assert (
            records[0]["kind"] == "run_started"
            and records[-1]["kind"] == "run_finished"
        )
        starts = [r for r in records if r["kind"] == "effect_started"]
        finishes = [r for r in records if r["kind"] == "effect_finished"]
        assert [r["ctx"]["path"] for r in starts] == [
            r["ctx"]["path"] for r in finishes
        ]
        assert all(r["ctx"]["attempt"] == 1 for r in starts)
        asked = [
            r["request"]["approval_id"]
            for r in records
            if r["kind"] == "human_requested"
        ]
        answered = [
            r["request"]["approval_id"]
            for r in records
            if r["kind"] == "human_resolved"
        ]
        assert len(asked) == 1 and asked == answered
        assert len(model.requests) == 1
    assert outcomes[0] == outcomes[1]


@pytest.mark.crash
@pytest.mark.xfail(strict=True, reason="#10", raises=NotImplementedError)
def test_O1_crash_replay_increments_only_inflight_attempt(crash_runner):
    crash_runner("init")
    assert crash_runner("start", crash="analyst.query2")[0] == 9
    crash_runner("resume")
    _, result = crash_runner("approve")
    starts = [r["ctx"] for r in result["observer"] if r["kind"] == "effect_started"]
    query = [r for r in starts if r["path"] == ["agent:0.0", "tool:2.0"]]
    assert [r["attempt"] for r in query] == [1, 2]
    assert len({(r["thread_id"], r["run_id"]) for r in starts}) == 1
    by_path = {}
    for ctx in starts:
        by_path.setdefault(tuple(ctx["path"]), []).append(ctx["attempt"])
    assert all(v == [1] for k, v in by_path.items() if k != ("agent:0.0", "tool:2.0"))
