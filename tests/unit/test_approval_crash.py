"""Ticket #5 (C2): a decision recorded just before a real process kill still holds.

The worker dies right after the desk commits the human's answer and before the
ask step is saved; a new process replays the run and the store answers it.
"""

import subprocess
import sys
import time

import pytest

from kernel.ports import Finished
from tests.support import Tools
from tests.unit.test_approval_flow import PausingHost, approve, gated_brain

RECORD_THEN_DIE = """
import os, sys
from pathlib import Path

from contract.approvals import ApprovalDesk
from contract.sqlite import SQLiteApprovalStore
from kernel.effects import AskHuman, Decision

class DieAfterCommit(SQLiteApprovalStore):
    def put(self, scope, decision):
        super().put(scope, decision)
        os._exit(9)

effect = AskHuman.model_validate_json(sys.argv[2])
decision = Decision.model_validate_json(sys.argv[3])
ApprovalDesk(DieAfterCommit(Path(sys.argv[1]))).settle(effect, decision, float(sys.argv[4]))
"""


@pytest.mark.crash
async def test_decision_committed_before_a_kill_is_answered_from_the_store(
    tmp_path, monkeypatch
):
    tools = Tools()
    host = PausingHost(tmp_path, gated_brain(approval_ttl_s=1), tools=tools)
    [request] = (await host.start()).requests
    emitted = host.emitted[request.approval_id]
    killed = subprocess.run(
        [
            sys.executable,
            "-c",
            RECORD_THEN_DIE,
            str(tmp_path / "harness.sqlite"),
            emitted.model_dump_json(),
            approve(request).model_dump_json(),
            str(time.time()),
        ],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert killed.returncode == 9, killed.stderr

    # A new worker, long after the request expired: the recorded decision runs.
    monkeypatch.setattr(time, "time", lambda: request.expires_at + 3600)
    replay = PausingHost(tmp_path, gated_brain(approval_ttl_s=1), tools=tools)
    done = await replay.start()
    assert isinstance(done, Finished) and done.result.status == "done"
    assert len(tools.calls) == 1
    assert replay.emitted == {}  # the human was not asked again
