"""The building-blocks test kit works before any block does (T0, #155): the fake
sandbox, Docker's gate, mem0 on a local config, the secret sentinels and the long
runs."""

import json
import socket
import sqlite3
import subprocess
import sys

import pytest

from contract.sandbox import SandboxGone
from kernel.ports import Finished
from tests.blocks import (
    SANDBOX_IMAGE,
    FakeSandboxBackend,
    docker_missing,
    require_docker,
)
from tests.support import ROOT


@pytest.fixture
def no_network(monkeypatch):
    """Any socket connection outside this machine fails the test."""
    real = socket.socket.connect

    def connect(self, address):
        host = address[0] if isinstance(address, tuple) else address
        if isinstance(host, str) and host not in ("127.0.0.1", "::1", "localhost"):
            raise AssertionError(f"network call to {address!r}")
        return real(self, address)

    monkeypatch.setattr(socket.socket, "connect", connect)


# ---- fake_sandbox


async def test_fake_sandbox_creates_attaches_and_deletes_by_name(fake_sandbox):
    box = await fake_sandbox.create("run-1")
    await box.write("/workspace/a.txt", b"hello")
    assert await box.read("/workspace/a.txt") == b"hello"
    again = await FakeSandboxBackend(fake_sandbox.root).attach("run-1")
    assert await again.read("/workspace/a.txt") == b"hello"
    assert fake_sandbox.files("run-1") == {"/workspace/a.txt": b"hello"}
    await fake_sandbox.delete("run-1")
    await fake_sandbox.delete("run-1")  # already gone: no error
    with pytest.raises(SandboxGone):
        await fake_sandbox.attach("run-1")
    with pytest.raises(SandboxGone):
        await again.run("echo hi")
    assert [e["op"] for e in fake_sandbox.events()] == [
        "create",
        "write",
        "delete",
        "delete",
    ]
    assert fake_sandbox.written() == [
        {"op": "write", "name": "run-1", "path": "/workspace/a.txt", "data": "hello"}
    ]


async def test_fake_sandbox_runs_a_tiny_shell_and_logs_each_command(fake_sandbox):
    box = await fake_sandbox.create("run-1")
    assert (await box.run("echo one two")).stdout == "one two\n"
    assert (await box.run("echo saved > /out.txt")).exit_code == 0
    assert (await box.run("echo more >> /out.txt")).exit_code == 0
    assert (await box.run("cat /out.txt")).stdout == "saved\nmore\n"
    assert (await box.run("cat /missing")).exit_code == 1
    assert (await box.run("exit 3")).exit_code == 3
    assert (await box.run("rm -rf /")).exit_code == 127
    env = (await box.run("env")).stdout
    assert env == "PATH=/usr/local/bin:/usr/bin:/bin\nHOME=/root\n"
    assert fake_sandbox.commands("run-1") == [
        "echo one two",
        "echo saved > /out.txt",
        "echo more >> /out.txt",
        "cat /out.txt",
        "cat /missing",
        "exit 3",
        "rm -rf /",
        "env",
    ]
    with pytest.raises(ValueError, match="outside the sandbox"):
        await box.write("../../escape", b"x")
    await fake_sandbox.delete("run-1")
    assert fake_sandbox.history()[0] == ("run-1", "echo one two")
    assert len(fake_sandbox.history()) == 8  # kept after the delete


async def test_fake_sandbox_has_no_network_unless_created_with_it(fake_sandbox):
    closed = await fake_sandbox.create("closed")
    opened = await fake_sandbox.create("open", network=True)
    refused = await closed.run("curl https://example.com")
    assert refused.exit_code != 0 and "no network" in refused.stderr
    assert (await opened.run("curl https://example.com")).exit_code == 0


async def test_fake_sandbox_can_lose_a_sandbox_and_count_creates(fake_sandbox):
    await fake_sandbox.create("run-1")
    fake_sandbox.lose("run-1")
    with pytest.raises(SandboxGone):
        await fake_sandbox.attach("run-1")
    await fake_sandbox.create("run-1")
    assert fake_sandbox.created("run-1") == 2
    assert [e["op"] for e in fake_sandbox.events()] == ["create", "create"]
    with pytest.raises(FileExistsError):
        await fake_sandbox.create("run-1")


KILLED = """
import asyncio, sys
from tests.blocks import FakeSandboxBackend

async def main(root):
    backend = FakeSandboxBackend(root)
    box = await backend.create("run-1")
    await box.run("echo first")
    await box.run("echo second")
    print("never")

asyncio.run(main(sys.argv[1]))
"""


async def test_fake_sandbox_outlives_a_process_killed_mid_command(fake_sandbox):
    process = subprocess.run(
        [sys.executable, "-c", KILLED, str(fake_sandbox.root)],
        cwd=ROOT,
        env={"CRASH_AT": "sandbox:echo second", "PYTHONPATH": str(ROOT)},
        capture_output=True,
        text=True,
        check=False,
    )
    assert process.returncode == 9, process.stderr
    assert "never" not in process.stdout
    box = await fake_sandbox.attach("run-1")  # left running, as a container is
    assert fake_sandbox.commands("run-1") == ["echo first", "echo second"]
    assert (await box.run("echo third")).stdout == "third\n"


# ---- docker_sandbox


def test_docker_gate_skips_locally_and_fails_in_ci():
    require_docker(None, ci=True)  # Docker present: nothing happens
    with pytest.raises(pytest.skip.Exception, match="Docker is missing locally"):
        require_docker("the docker CLI is not installed", ci=False)
    with pytest.raises(pytest.fail.Exception, match="Docker is required in CI"):
        require_docker("the docker CLI is not installed", ci=True)


def test_docker_probe_says_why_docker_is_missing(monkeypatch):
    monkeypatch.setattr("shutil.which", lambda name: None)
    assert docker_missing() == "the docker CLI is not installed"


def test_the_sandbox_image_is_pinned():
    name, _, tag = SANDBOX_IMAGE.partition(":")
    assert name == "python" and tag.count(".") >= 2 and "latest" not in tag


def test_docker_sandbox_fixture_reaches_the_backend_or_skips(request):
    if docker_missing() is not None:
        with pytest.raises(pytest.skip.Exception):
            request.getfixturevalue("docker_sandbox")
        return
    # Docker is here: the fixture builds a DockerSandbox, a stub until #160.
    with pytest.raises(NotImplementedError, match="#160"):
        request.getfixturevalue("docker_sandbox")


# ---- mem0_local


def test_mem0_local_runs_mem0_with_no_network(mem0_local, no_network):
    from mem0 import Memory

    memory = Memory.from_config(mem0_local)
    added = memory.add("Alice likes green tea", user_id="u1", infer=False)
    key = added["results"][0]["id"]
    memory.add("Bob likes black coffee", user_id="u2", infer=False)
    hits = memory.search("green tea", filters={"user_id": "u1"})["results"]
    assert [h["memory"] for h in hits] == ["Alice likes green tea"]
    assert memory.search("green tea", filters={"user_id": "u3"})["results"] == []
    memory.delete(key)
    assert memory.get_all(filters={"user_id": "u1"})["results"] == []
    memory.vector_store.client.close()
    reopened = Memory.from_config(mem0_local)  # on disk, as X16's processes need
    left = reopened.get_all(filters={"user_id": "u2"})["results"]
    assert [m["memory"] for m in left] == ["Bob likes black coffee"]
    reopened.vector_store.client.close()


# ---- secret_sentinels


def test_secret_sentinels_find_each_value_wherever_it_is(secret_sentinels, tmp_path):
    database = tmp_path / "stores" / "harness.sqlite"
    database.parent.mkdir()
    with sqlite3.connect(database) as db:
        db.execute("CREATE TABLE ledger (key TEXT, result BLOB)")
        db.execute(
            "INSERT INTO ledger VALUES ('k', ?)", (secret_sentinels.text().encode(),)
        )
        db.execute("CREATE TABLE outbox (event TEXT)")
        db.execute("INSERT INTO outbox VALUES ('clean')")
    (tmp_path / "stores" / "spans.jsonl").write_text(
        json.dumps({"attributes": {"x": secret_sentinels.personal}})
    )
    found = secret_sentinels.leaks(
        stores=tmp_path / "stores",
        events=[{"delta": "fine"}],
        view=[{"text": secret_sentinels.secret}],
    )
    assert found == {
        "stores:harness.sqlite:ledger": list(secret_sentinels.values),
        "stores:spans.jsonl": [secret_sentinels.personal],
        "view": [secret_sentinels.secret],
    }
    assert secret_sentinels.leaks(clean={"a": "[redacted:email]"}, text="x") == {}


# ---- long_runs


@pytest.mark.parametrize("name", ["coding", "chat"])
async def test_long_runs_finish_on_todays_harness_and_replay(long_runs, name):
    harness, status, model = await long_runs.record(name)
    run = long_runs.runs[name]
    assert isinstance(status, Finished)
    assert (status.result.status, status.result.answer) == ("done", run.answer)
    last_view = json.dumps(model.requests[-1].messages)
    assert len(last_view) > 90_000  # far past any threshold a test sets
    report = await harness.replay(status.run_id)
    assert report.first_divergence is None and report.live_calls == 0
    assert report.result is not None and report.result.answer == run.answer


def test_long_run_scripts_add_summary_steps(long_runs):
    script = long_runs.coding.script(summaries={0: "S0", 1: "S1"})
    assert ("summary:0",) in script and ("summary:1",) in script
    assert len([p for p in script if p[0].startswith("llm:")]) == 13
