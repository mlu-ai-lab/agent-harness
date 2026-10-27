import json
from collections import Counter

import pytest

from tests.scenario import ANSWER
from tests.support import ExecutionLog, run_process


def status(result):
    return result["status"]


def approval(result):
    requests = status(result)["requests"]
    assert len(requests) == 1
    return requests[0]


def assert_answer(result, answer=ANSWER):
    assert status(result)["result"]["status"] == "done"
    assert status(result)["result"]["answer"] == answer


def baseline(folder):
    run_process(folder, "init")
    run_process(folder, "start")
    _, result = run_process(folder, "approve")
    assert_answer(result)
    return ExecutionLog(folder / "executions.log").counts()


@pytest.mark.xfail(strict=True, reason="#12", raises=NotImplementedError)
def test_X0_pause_approve_order_and_stream(
    crash_runner, exec_log, fake_service, stream_checker
):
    crash_runner("init")
    _, paused = crash_runner("start")
    req = approval(paused)
    assert req["tool"] == "pause_campaign" and len(req["args_hash"]) == 64
    assert req["target_call_id"] == "call_0"
    assert req["scope"]["path"][:1] == ["agent:0.1"]
    assert fake_service.actions() == []
    _, done = crash_runner("approve")
    assert_answer(done)
    assert all(n == 1 for n in exec_log.counts().values())
    assert len(fake_service.actions()) == len(fake_service.calls()) == 1
    by = stream_checker(done["events"], finished=2)
    assert any(e["outcome"]["type"] == "suspended" for e in by["SUBAGENT_FINISHED"])
    interrupts = next(
        e for e in by["RUN_FINISHED"] if e["outcome"]["type"] == "interrupt"
    )["outcome"]["interrupts"]
    assert interrupts[0]["metadata"]["args_hash"] == req["args_hash"]
    assert interrupts[0]["subagentRunId"].endswith("agent:0.1")
    assert interrupts[0]["toolCallId"].endswith("call_0")


@pytest.mark.xfail(strict=True, reason="#12", raises=NotImplementedError)
def test_X1_only_inflight_query_repeats(crash_runner, exec_log):
    crash_runner("init")
    code, _ = crash_runner("start", crash="analyst.query2")
    assert code == 9
    before = exec_log.counts()
    assert before["tool query_metrics:country"] == 1
    crash_runner("resume")
    _, done = crash_runner("approve")
    assert_answer(done)
    counts = exec_log.counts()
    assert counts["tool query_metrics:country"] == 2
    for key, count in before.items():
        if key != "tool query_metrics:country":
            assert counts[key] == count == 1, key


@pytest.mark.xfail(strict=True, reason="#12", raises=NotImplementedError)
def test_X2_stale_hash_gets_new_approval(crash_runner, fake_service):
    crash_runner("init")
    _, paused = crash_runner("start")
    original = approval(paused)
    _, again = crash_runner("approve-tampered")
    assert fake_service.actions() == fake_service.calls() == []
    fresh = approval(again)
    assert fresh["approval_id"] != original["approval_id"]
    assert fresh["args_hash"] == original["args_hash"]
    _, done = crash_runner("approve")
    assert_answer(done)


@pytest.mark.xfail(strict=True, reason="#12", raises=NotImplementedError)
def test_X3_commit_before_crash_is_deduped(
    crash_runner, exec_log, fake_service, stream_checker
):
    crash_runner("init")
    # First kill leaves one unfinished segment before the commit kill.
    assert crash_runner("start", crash="analyst.query2")[0] == 9
    crash_runner("resume")
    code, _ = crash_runner("approve", crash="fixer.after_commit")
    assert code == 9 and len(fake_service.actions()) == 1
    _, done = crash_runner("resume")
    assert_answer(done)
    assert len(fake_service.calls()) == 2 and len(fake_service.actions()) == 1
    assert len(set(fake_service.calls())) == 1
    assert all(n == 1 for key, n in exec_log.counts().items() if key.startswith("llm "))
    stream_checker(done["events"], finished=2, dangling=2)


@pytest.mark.xfail(strict=True, reason="#12", raises=NotImplementedError)
def test_X4_only_root_model_repeats(tmp_path, crash_runner, exec_log):
    base = tmp_path / "baseline"
    base.mkdir()
    expected = baseline(base)
    crash_runner("init")
    assert crash_runner("start", crash="after_llm:/llm:0")[0] == 9
    crash_runner("resume")
    _, done = crash_runner("approve")
    assert_answer(done)
    assert exec_log.counts() == expected + Counter({"llm /llm:0": 1})


@pytest.mark.xfail(strict=True, reason="#12", raises=NotImplementedError)
@pytest.mark.parametrize("same_thread", [True, False])
def test_X5_pin_survives_edit_and_new_run_repins(
    crash_runner, fake_service, same_thread
):
    crash_runner("init")
    assert crash_runner("start", crash="after_llm:/agent:0.0/llm:0")[0] == 9
    crash_runner("edit-skill")
    crash_runner("resume")
    _, done = crash_runner("approve")
    assert_answer(done)
    thread = "investigation" if same_thread else "other"
    _, paused = crash_runner("start", thread=thread)
    req = approval(paused)
    assert req["scope"]["run_id"] != status(done)["run_id"]
    assert len(fake_service.actions()) == 1
    _, new = crash_runner("approve", thread=thread)
    assert_answer(new, ANSWER.replace("v1", "v2"))
    assert len(fake_service.actions()) == 2


@pytest.mark.xfail(strict=True, reason="#12", raises=NotImplementedError)
def test_X6_events_written_before_checkpoint_are_seen_once(
    crash_runner, exec_log, stream_checker
):
    crash_runner("init")
    assert crash_runner("start", crash="after_emit:/agent:0.0/llm:1")[0] == 9
    crash_runner("resume")
    _, done = crash_runner("approve")
    assert_answer(done)
    assert exec_log.counts()["llm /agent:0.0/llm:1"] == 2
    stream_checker(done["events"], finished=2, dangling=1)


@pytest.mark.xfail(strict=True, reason="#12", raises=NotImplementedError)
def test_X9_run_id_persisted_before_first_effect(tmp_path, crash_runner, fake_service):
    crash_runner("init")
    assert crash_runner("start", crash="after_start")[0] == 9
    from contract.outbox import Outbox
    from contract.sqlite import SQLiteOutboxStore

    events = Outbox(SQLiteOutboxStore(tmp_path / "harness.sqlite")).read()
    start = next(e for e in events if e["type"] == "RUN_STARTED")
    run_id = start["runId"].rsplit(".", 1)[0]
    _, paused = crash_runner("resume")
    assert status(paused)["run_id"] == run_id
    assert approval(paused)["scope"]["run_id"] == run_id
    _, done = crash_runner("approve")
    assert status(done)["run_id"] == run_id
    assert_answer(done)
    records = [
        json.loads(line)
        for line in (tmp_path / "observer.jsonl").read_text().splitlines()
    ]
    assert {r["ctx"]["run_id"] for r in records if "ctx" in r} == {run_id}
