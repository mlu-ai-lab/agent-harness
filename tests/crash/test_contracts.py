"""Crash portions of O1/R2 also run with the required tests/crash command."""

import pytest

pytestmark = pytest.mark.contract


@pytest.mark.crash
@pytest.mark.xfail(strict=True, reason="#10", raises=NotImplementedError)
def test_O1_crash_replay_counts_physical_attempts(crash_runner):
    crash_runner("init", scenario="observer")
    assert crash_runner("start", crash="analyst.query2", scenario="observer")[0] == 9
    crash_runner("resume", scenario="observer")
    _, result = crash_runner("approve", scenario="observer")
    starts = [r["ctx"] for r in result["observer"] if r["kind"] == "effect_started"]
    query = [r for r in starts if r["path"] == ["agent:0.0", "tool:2.0"]]
    assert [r["attempt"] for r in query] == [1, 2]
    assert len({(r["thread_id"], r["run_id"]) for r in starts}) == 1
    by_path = {}
    for ctx in starts:
        by_path.setdefault(tuple(ctx["path"]), []).append(ctx["attempt"])
    completed_before_kill = {
        ("llm:0",),
        ("agent:0.0", "llm:0"),
        ("agent:0.0", "llm:1"),
        ("agent:0.0", "llm:2"),
        ("agent:0.0", "tool:0.0"),
        ("agent:0.0", "tool:1.0"),
    }
    assert completed_before_kill <= by_path.keys()
    assert all(by_path[path] == [1] for path in completed_before_kill)
    # Agent tasks and approval waits may re-enter after a kill or a pause.
    assert all(
        attempts == list(range(1, len(attempts) + 1)) for attempts in by_path.values()
    )


@pytest.mark.crash
@pytest.mark.xfail(strict=True, reason="#12", raises=NotImplementedError)
@pytest.mark.parametrize(
    "case", ["X0", "X1", "X2", "X3", "X4", "X5_same", "X5_other", "X6", "X9"]
)
def test_R2_full_crash_catalogue_on_durable_runtime(case, request):
    import inspect

    from tests.crash import test_investigation as scenarios

    test_id = case.split("_")[0]
    scenario = next(
        value
        for name, value in vars(scenarios).items()
        if name.startswith("test_" + test_id + "_")
    )
    arguments = {
        name: (
            case == "X5_same"
            if name == "same_thread"
            else request.getfixturevalue(name)
        )
        for name in inspect.signature(scenario).parameters
    }
    scenario(**arguments)
