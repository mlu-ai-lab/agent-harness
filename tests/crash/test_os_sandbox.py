"""OSB-S2: HTTP admission and real worker takeover during a native command."""

import asyncio
import json
import os
import signal
import subprocess
import sys
import tempfile
from contextlib import contextmanager, suppress

import pytest

from contract.sandbox import sandbox_name
from tests.os_sandbox_worker import agent, command_script, finish, results
from tests.server import service_harness
from tests.support import ROOT, ExecutionLog, ScriptedModel
from tests.workers import FakeClock


@contextmanager
def worker(root, database, name):
    with (root / f"{name}.log").open("w") as log:
        process = subprocess.Popen(
            [sys.executable, "-m", "tests.os_sandbox_worker", str(root), database],
            cwd=ROOT,
            stdout=log,
            stderr=log,
            start_new_session=True,
        )
    try:
        yield process
    finally:
        with suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGKILL)
        process.wait(timeout=10)


@pytest.mark.parametrize("tmp_stores", ["postgres"], indirect=True)
@pytest.mark.xfail(strict=True, reason="#470", raises=NotImplementedError)
async def test_OSB_S2_killed_worker_does_not_reissue_commands_or_model_calls(
    api_client, tmp_stores, tmp_path, monkeypatch
):
    scratch_root = tmp_path / "scratch"
    scratch_root.mkdir()
    monkeypatch.setenv("TMPDIR", str(scratch_root))
    monkeypatch.setattr(tempfile, "tempdir", str(scratch_root))
    monkeypatch.setenv("HARNESS_CODE_VERSION", "osb")
    commands = [
        "printf 'finished\n' >> history",
        "printf 'interrupted\n' >> history; sleep 60",
        "cat history survivor",
    ]
    (tmp_path / "commands.json").write_text(json.dumps(commands))
    clock = FakeClock(tmp_path / "clock")
    files = {"runner": agent()}
    harness = service_harness(
        tmp_path,
        files,
        ScriptedModel(command_script(commands)),
        database=tmp_stores.database,
    )
    api = await api_client(harness=harness, auth="header")
    client = api.client()
    thread, run, status = await api.start(client, "runner", "Run through a worker kill")
    assert status == "queued"
    box_name = sandbox_name(thread, run)

    with worker(tmp_path, tmp_stores.database, "first-worker") as first:
        async with asyncio.timeout(30):
            while True:
                assert first.poll() is None, (tmp_path / "first-worker.log").read_text()
                for history in scratch_root.rglob(f"{box_name}/history"):
                    if history.read_text() == "finished\ninterrupted\n":
                        break
                else:
                    await asyncio.sleep(0.05)
                    continue
                break
        first.kill()
        assert first.wait(timeout=10) == -signal.SIGKILL

    # This unlogged file distinguishes reattach from a clean rebuild.
    history.with_name("survivor").write_text("same scratch\n")
    clock.advance(60)
    with worker(tmp_path, tmp_stores.database, "replacement") as replacement:
        events = await finish(api, client, thread, run)
        assert replacement.poll() is None, (tmp_path / "replacement.log").read_text()

    first_result, interrupted, last = results(events)
    assert json.loads(first_result)["exit_code"] == 0
    assert interrupted.startswith("unknown_outcome:")
    resumed = json.loads(last)
    assert (resumed["exit_code"], resumed["stdout"]) == (
        0,
        "finished\ninterrupted\nsame scratch\n",
    )
    assert ExecutionLog(tmp_path / "calls.log").counts() == {
        f"llm /llm:{number}": 1 for number in range(4)
    }
