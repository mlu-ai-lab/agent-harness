"""A kill in the middle of a rebuild (option D, ADR 0096): the half-rebuilt
sandbox is never taken for the run's sandbox; the next resume rebuilds it whole.

Grafted from arena candidate B (#160).
"""

import pytest

from tests.blocks import FakeSandboxBackend, run_blocks
from tests.blocks_scenario import SANDBOX_ANSWER
from tests.support import ExecutionLog


@pytest.mark.crash
def test_a_kill_mid_rebuild_discards_the_partial_sandbox(tmp_path):
    code, _ = run_blocks(tmp_path, "sandbox", "start", crash="sandbox:echo three")
    assert code == 9
    run_blocks(tmp_path, "sandbox", "lose")
    code, _ = run_blocks(tmp_path, "sandbox", "resume", crash="sandbox:echo two")
    assert code == 9  # killed while replaying the second command
    backend = FakeSandboxBackend(tmp_path / "sandboxes")
    [name] = backend.names()
    assert backend.commands(name) == ["echo one", "echo two"]

    _, result = run_blocks(tmp_path, "sandbox", "resume")
    assert result["status"]["result"]["answer"] == SANDBOX_ANSWER
    assert backend.created(name) == 3  # the partial one was deleted and rebuilt
    assert backend.names() == []
    assert [command for _, command in backend.history()] == [
        "echo one",
        "echo two",
        "echo three",
        "echo one",
        "echo two",
        "echo one",
        "echo two",
    ]
    calls = ExecutionLog(tmp_path / "executions.log").counts()
    assert {n for line, n in calls.items() if line.startswith("llm ")} == {1}
