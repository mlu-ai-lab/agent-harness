"""X12–X17 (building blocks): real process kills at the blocks' worst moments.

Each step is a fresh process running tests/blocks_scenario.py on LangGraph over
SQLite; the kill points are listed there. "No model call ran twice" is read from
the execution log every process appends to.
"""

import pytest

from contract.memory import scope_key
from contract.sandbox import sandbox_name
from tests.blocks import FakeSandboxBackend, run_blocks
from tests.blocks_scenario import ALICE, PROJECT, SANDBOX_ANSWER, SUMMARIES, THREAD
from tests.support import ExecutionLog, stub_xfail

ORIGINAL = (PROJECT / "src" / "app.py").read_text()
EDITED = ORIGINAL.replace("return a - b", "return b - a")


def model_calls(folder):
    return {
        line: count
        for line, count in ExecutionLog(folder / "executions.log").counts().items()
        if line.startswith("llm ")
    }


def done_with(result, answer):
    status = result["status"]
    assert "result" in status, status  # Finished, not Paused
    assert (status["result"]["status"], status["result"]["answer"]) == ("done", answer)


@stub_xfail("#160")
def test_X12_a_kill_mid_command_reattaches_and_never_repeats_a_command(tmp_path):
    code, _ = run_blocks(tmp_path, "sandbox", "start", crash="sandbox:echo three")
    assert code == 9
    backend = FakeSandboxBackend(tmp_path / "sandboxes")
    [name] = backend.names()  # left running
    _, result = run_blocks(tmp_path, "sandbox", "resume")
    done_with(result, SANDBOX_ANSWER)
    run_id = result["status"]["run_id"]
    assert name == sandbox_name(THREAD, run_id)
    assert backend.created(name) == 1  # reattached by name
    assert [c for _, c in backend.history()] == ["echo one", "echo two", "echo three"]
    last = result["views"][-1]
    assert "unknown_outcome" in last  # the killed command is never rerun blindly
    assert set(model_calls(tmp_path).values()) == {1}


@stub_xfail("#160")
def test_X13_a_lost_sandbox_is_rebuilt_from_its_log_with_no_model_call(tmp_path):
    code, _ = run_blocks(tmp_path, "sandbox", "start", crash="sandbox:echo three")
    assert code == 9
    run_blocks(tmp_path, "sandbox", "lose")
    backend = FakeSandboxBackend(tmp_path / "sandboxes")
    assert backend.names() == []
    _, result = run_blocks(tmp_path, "sandbox", "resume")
    done_with(result, SANDBOX_ANSWER)  # X12's answer
    name = sandbox_name(THREAD, result["status"]["run_id"])
    assert backend.created(name) == 2  # a fresh sandbox
    history = [c for _, c in backend.history()]
    # The finished commands, replayed in finish order; the killed one is not.
    assert history == ["echo one", "echo two", "echo three", "echo one", "echo two"]
    assert set(model_calls(tmp_path).values()) == {1}


@stub_xfail("#161")
def test_X14_a_kill_after_apply_changes_wrote_the_real_files_applies_once(tmp_path):
    _, paused = run_blocks(tmp_path, "workspace", "start")
    assert paused["status"]["requests"], paused["status"]
    code, _ = run_blocks(
        tmp_path, "workspace", "approve", crash="after_tool:apply_changes"
    )
    assert code == 9
    real = tmp_path / "project" / "src" / "app.py"
    assert real.read_text() == EDITED  # written before the kill
    written = real.stat().st_mtime_ns
    _, result = run_blocks(tmp_path, "workspace", "resume")
    done_with(result, "applied")
    assert real.read_text() == EDITED
    assert real.stat().st_mtime_ns == written  # the stored result, not a second apply
    assert "Error (" not in result["views"][-1]


@stub_xfail("#162")
def test_X15_a_kill_before_the_summary_was_saved_repeats_only_the_summary(tmp_path):
    code, _ = run_blocks(tmp_path, "summary", "start", crash="after_llm:/summary:0")
    assert code == 9
    _, result = run_blocks(tmp_path, "summary", "resume")
    assert result["status"]["result"]["status"] == "done"
    calls = model_calls(tmp_path)
    assert calls.pop("llm /summary:0") == 2  # only the summary call repeats
    assert set(calls.values()) == {1}


@stub_xfail("#162")
def test_X15_a_kill_after_the_summary_was_saved_repeats_nothing(tmp_path):
    code, _ = run_blocks(tmp_path, "summary", "start", crash="after_saved:summary:0")
    assert code == 9
    _, result = run_blocks(tmp_path, "summary", "resume")
    assert result["status"]["result"]["status"] == "done"
    assert set(model_calls(tmp_path).values()) == {1}
    first_view = result["views"][0]  # the first call after the resume
    assert SUMMARIES[0] in first_view


@stub_xfail("#164")
@pytest.mark.parametrize("scenario", ["memory-builtin", "memory-mem0"])
def test_X16_a_kill_after_remember_committed_leaves_one_memory(tmp_path, scenario):
    code, _ = run_blocks(tmp_path, scenario, "start", crash="after_remember")
    assert code == 9
    _, result = run_blocks(tmp_path, scenario, "resume")
    done_with(result, "remembered")  # the uninterrupted answer
    keys = (tmp_path / "keys.log").read_text().splitlines()
    assert len(set(keys)) == 1  # one idempotency key, whatever ran again
    assert len(entries(tmp_path, scenario)) == 1


def entries(folder, scenario):
    """The memories the provider holds for Alice, read with a fresh provider."""
    import asyncio

    from tests.blocks import mem0_config, mem0_offline

    if scenario == "memory-builtin":
        from ports.harness import HarnessMemory

        provider = HarnessMemory(folder / "memory.sqlite")
    else:
        mem0_offline()
        from ports.mem0 import Mem0Memory

        provider = Mem0Memory(mem0_config(folder / "mem0"))
    hits = asyncio.run(
        provider.recall(scope_key(ALICE, "keeper"), "green tea", limit=10)
    )
    return [h for h in hits if h.text == "Alice likes green tea"]


@stub_xfail("#132")
def test_X17_kills_while_waiting_and_after_answers_ask_nothing_again(tmp_path):
    _, paused = run_blocks(tmp_path, "questions", "start")
    requests = paused["status"]["requests"]
    assert len(requests) == 2  # a question and an approval
    _, waiting = run_blocks(
        tmp_path, "questions", "resume"
    )  # a new process, no answers
    assert (
        waiting["status"]["requests"] == requests
    )  # the same pause, not new questions
    code, _ = run_blocks(tmp_path, "questions", "approve", crash="before_tool:publish")
    assert code == 9  # the answers were saved; the run had not continued
    _, result = run_blocks(tmp_path, "questions", "resume")
    done_with(result, "planned")
    log = ExecutionLog(tmp_path / "executions.log").counts()
    assert log["tool publish"] == 1  # the approved call ran once
    assert "Tuesday" in result["views"][-1]  # the saved answer reached the model
    assert set(model_calls(tmp_path).values()) == {1}
