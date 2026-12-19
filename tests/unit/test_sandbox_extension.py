"""SandboxExtension on the fake sandbox (#160, F7, ADR 0096): run_command, option
D's reattach and rebuild, the rebuild's exit-code check, and clean-up."""

import asyncio
import time

import pytest

from contract.fence import Fence, StaleFence, fenced
from contract.sandbox import SandboxGone, sandbox_name
from contract.sqlite import SQLiteSandboxLog
from features.sandbox import (
    COMMAND_TIMEOUT_S,
    SandboxExtension,
    backend_kind,
    release,
    sweep,
)
from kernel.effects import ToolCall, ToolFailure
from kernel.ids import RunScope, idempotency_key
from kernel.pipeline import Pipeline, Stage
from kernel.ports import ToolContext
from tests.blocks import FakeSandboxBackend
from tests.support import spec


@pytest.fixture
def backend(tmp_path):
    return FakeSandboxBackend(tmp_path / "sandboxes")


@pytest.fixture
def log(tmp_path):
    return SQLiteSandboxLog(tmp_path / "harness.sqlite")


class Inner:
    """The port under the extension: records what reached it."""

    def __init__(self):
        self.calls = []

    async def run(self, call, ctx):
        self.calls.append(call.name)
        return "inner"


def context(extension, path, name="run_command", run="r"):
    scope = RunScope(thread_id="t", run_id=run, path=path)
    tool = next((s for s in extension.answers if s.name == name), None)
    return ToolContext(
        scope=scope,
        idempotency_key=idempotency_key(scope),
        attempt=1,
        spec=tool or spec(name),
    )


async def command(extension, path, text, inner=None, run="r"):
    port = extension.wrap_tools(inner or Inner())
    call = ToolCall(id="c", name="run_command", args={"command": text})
    return await port.run(call, context(extension, path, run=run))


async def test_run_command_runs_in_the_runs_sandbox_and_logs_what_finished(
    backend, log
):
    extension = SandboxExtension(backend, log)
    first = await command(extension, ("tool:0.0",), "echo hello")
    assert first == {"exit_code": 0, "stdout": "hello\n", "stderr": ""}
    await command(extension, ("tool:1.0",), "exit 3")
    name = sandbox_name("t", "r")
    assert backend.names() == [name] and backend.created(name) == 1
    assert backend.settings(name)["network"] is False
    assert log.commands("t", "r") == [
        {
            "op": "run",
            "command": "echo hello",
            "timeout_s": COMMAND_TIMEOUT_S,
            "exit_code": 0,
        },
        {
            "op": "run",
            "command": "exit 3",
            "timeout_s": COMMAND_TIMEOUT_S,
            "exit_code": 3,
        },
    ]
    assert log.tracked(name) == backend_kind(backend) == "FakeSandboxBackend"


async def test_other_calls_pass_through_and_create_no_sandbox(backend, log):
    extension = SandboxExtension(backend, log)
    inner = Inner()
    port = extension.wrap_tools(inner)
    call = ToolCall(id="c", name="lookup", args={})
    assert await port.run(call, context(extension, ("tool:0.0",), "lookup")) == "inner"
    reattach = extension.reattach.wrap_tools(inner)
    assert (
        await reattach.run(call, context(extension, ("tool:0.0",), "lookup")) == "inner"
    )
    assert inner.calls == ["lookup", "lookup"] and backend.names() == []


async def test_a_lost_sandbox_is_rebuilt_from_the_log_in_finish_order(backend, log):
    extension = SandboxExtension(backend, log)
    await command(extension, ("tool:0.0",), "echo a > /f")
    await command(extension, ("tool:1.0",), "echo b >> /f")
    name = sandbox_name("t", "r")
    backend.lose(name)
    later = SandboxExtension(backend, log)  # a fresh process
    result = await command(later, ("tool:2.0",), "cat /f")
    assert result["stdout"] == "a\nb\n"
    assert backend.created(name) == 2
    assert backend.commands(name) == ["echo a > /f", "echo b >> /f", "cat /f"]


async def test_the_reattach_stage_restores_the_sandbox_before_the_ledger(backend, log):
    extension = SandboxExtension(backend, log)
    await command(extension, ("tool:0.0",), "echo a > /f")
    name = sandbox_name("t", "r")
    backend.lose(name)
    inner = Inner()  # stands for the ledger answering from its entry
    port = extension.reattach.wrap_tools(inner)
    call = ToolCall(id="c", name="run_command", args={"command": "echo x"})
    assert await port.run(call, context(extension, ("tool:1.0",))) == "inner"
    assert backend.files(name) == {"/f": b"a\n"}  # rebuilt, the call itself not run
    assert extension.reattach.stage < Stage.LEDGER < extension.stage
    assert extension.reattach.provides == frozenset()


async def test_a_replayed_command_that_exits_differently_fails_the_call_once(
    backend, log
):
    extension = SandboxExtension(backend, log)
    await command(extension, ("tool:0.0",), "echo a > /f")
    # A command that read a file no logged command wrote: it can't exit the same.
    log.append(
        RunScope(thread_id="t", run_id="r", path=("tool:1.0",)),
        {"op": "run", "command": "cat /g", "timeout_s": 300, "exit_code": 0},
    )
    backend.lose(sandbox_name("t", "r"))
    with pytest.raises(ToolFailure) as failure:
        await command(extension, ("tool:2.0",), "echo after")
    assert failure.value.kind == "permanent"
    assert "`cat /g` exited 1, not 0" in str(failure.value)
    assert "did not run" in str(failure.value)
    # The rebuilt sandbox stays; the next call runs in it.
    again = await command(extension, ("tool:3.0",), "cat /f")
    assert again["stdout"] == "a\n"
    assert backend.commands(sandbox_name("t", "r")) == [
        "echo a > /f",
        "cat /g",
        "cat /f",
    ]


class Exploding(FakeSandboxBackend):
    async def attach(self, name):
        box = await super().attach(name)

        async def run(command, *, timeout_s=None):
            raise RuntimeError("the daemon went away")

        box.run = run
        return box


async def test_a_command_that_raises_is_unknown_and_not_logged(tmp_path, log):
    backend = Exploding(tmp_path / "sandboxes")
    await backend.create(sandbox_name("t", "r"))
    extension = SandboxExtension(backend, log)
    with pytest.raises(ToolFailure) as failure:
        await command(extension, ("tool:0.0",), "echo hi")
    assert failure.value.kind == "unknown_outcome"
    assert "the daemon went away" in str(failure.value)
    assert log.commands("t", "r") == []


async def test_concurrent_first_commands_create_one_sandbox(backend, log):
    extension = SandboxExtension(backend, log)
    await asyncio.gather(
        *(command(extension, (f"tool:0.{i}",), f"echo {i}") for i in range(4))
    )
    assert backend.created() == 1
    assert len(log.commands("t", "r")) == 4


async def test_with_network_run_command_is_a_write_that_needs_approval(backend, log):
    extension = SandboxExtension(backend, log, network=True)
    [tool] = extension.answers
    assert (tool.risk, tool.requires_approval) == ("write", True)
    [contained] = SandboxExtension(backend, log).answers
    assert (contained.risk, contained.requires_approval) == ("contained", False)
    await command(extension, ("tool:0.0",), "curl https://example.com")
    assert backend.settings(sandbox_name("t", "r"))["network"] is True


def test_the_pipeline_orders_the_two_stages_around_the_ledger(backend, log):
    extension = SandboxExtension(backend, log)
    ordered = Pipeline([extension, extension.reattach]).extensions
    assert ordered == [extension.reattach, extension]


def test_ttl_must_be_a_positive_finite_number(backend, log):
    for bad in (0, -1, float("inf"), float("nan")):
        with pytest.raises(ValueError, match="ttl_s"):
            SandboxExtension(backend, log, ttl_s=bad)


async def test_the_sweep_deletes_expired_sandboxes_its_backend_holds(backend, log):
    old, fresh = sandbox_name("t", "old"), sandbox_name("t", "fresh")
    for name, expires in ((old, 10.0), (fresh, 1000.0)):
        log.track(name, backend_kind(backend), expires)
        await backend.create(name)
    log.track("elsewhere", "E2BSandbox", 10.0)  # another backend's: left alone
    assert await sweep(backend, log, now=100.0) == [old]
    assert backend.names() == [fresh]
    assert log.tracked(old) is None and log.tracked("elsewhere") == "E2BSandbox"


async def test_release_deletes_only_a_sandbox_the_index_tracked(backend, log):
    extension = SandboxExtension(backend, log)
    await command(extension, ("tool:0.0",), "echo hi")
    await release(backend, log, "t", "r")
    name = sandbox_name("t", "r")
    assert backend.names() == [] and log.tracked(name) is None
    assert backend.events()[-1] == {"op": "delete", "name": name}
    await release(backend, log, "t", "never-ran")  # nothing tracked: no backend call
    assert backend.events()[-1] == {"op": "delete", "name": name}


async def test_a_sandbox_gone_from_under_a_command_is_unknown(backend, log):
    extension = SandboxExtension(backend, log)
    await command(extension, ("tool:0.0",), "echo hi")

    class Vanishing(FakeSandboxBackend):
        async def attach(self, name):
            box = await super().attach(name)
            backend.lose(name)  # deleted between attach and run
            return box

    vanishing = SandboxExtension(Vanishing(backend.root), log)
    with pytest.raises(ToolFailure) as failure:
        await command(vanishing, ("tool:1.0",), "echo again")
    assert failure.value.kind == "unknown_outcome"
    assert SandboxGone.__name__ in str(failure.value)


class Down(FakeSandboxBackend):
    """A backend whose daemon is down: nothing can be attached or created."""

    async def attach(self, name):
        raise ConnectionError("daemon down")

    async def create(self, name, *, network=False):
        raise ConnectionError("daemon down")


async def test_an_unreachable_backend_is_retryable_with_nothing_sent(tmp_path, log):
    extension = SandboxExtension(Down(tmp_path / "sandboxes"), log)
    with pytest.raises(ToolFailure) as failure:
        await command(extension, ("tool:0.0",), "echo hi")
    assert failure.value.kind == "retryable" and failure.value.nothing_sent
    assert "daemon down" in str(failure.value)


async def test_the_reattach_stage_never_hides_what_the_ledger_answers(tmp_path, log):
    extension = SandboxExtension(Down(tmp_path / "sandboxes"), log)
    inner = Inner()  # the ledger, answering a killed call from its entry
    port = extension.reattach.wrap_tools(inner)
    call = ToolCall(id="c", name="run_command", args={"command": "echo x"})
    assert await port.run(call, context(extension, ("tool:0.0",))) == "inner"


async def test_a_stale_execution_stops_at_the_reattach_stage(backend, log):
    extension = SandboxExtension(backend, log)
    port = extension.reattach.wrap_tools(Inner())
    call = ToolCall(id="c", name="run_command", args={"command": "echo x"})
    with fenced(Fence(thread_id="t", token=3)), pytest.raises(StaleFence):
        await port.run(call, context(extension, ("tool:0.0",)))
    assert backend.names() == []  # tracked first, so nothing was created


async def test_a_rebuild_mismatch_at_the_reattach_stage_waits_for_the_next_call(
    backend, log
):
    # The killed call's ledger answer passes through; the next call that would
    # run reports the changed command instead of running (judge's finding).
    extension = SandboxExtension(backend, log)
    await command(extension, ("tool:0.0",), "echo a > /f")
    log.append(
        RunScope(thread_id="t", run_id="r", path=("tool:1.0",)),
        {"op": "run", "command": "cat /g", "timeout_s": 300, "exit_code": 0},
    )
    backend.lose(sandbox_name("t", "r"))
    inner = Inner()  # the ledger, answering the killed call unknown_outcome
    port = extension.reattach.wrap_tools(inner)
    call = ToolCall(id="c", name="run_command", args={"command": "echo killed"})
    assert await port.run(call, context(extension, ("tool:2.0",))) == "inner"
    with pytest.raises(ToolFailure) as failure:
        await command(extension, ("tool:3.0",), "echo next")
    assert failure.value.kind == "permanent"
    assert "`cat /g` exited 1, not 0" in str(failure.value)
    assert (await command(extension, ("tool:4.0",), "cat /f"))["stdout"] == "a\n"


async def test_a_networked_command_is_never_logged_for_a_rebuild(backend, log):
    extension = SandboxExtension(backend, log, network=True)
    await command(extension, ("tool:0.0",), "curl https://example.com")
    assert log.commands("t", "r") == []  # a write: a rebuild never sends it again
    backend.lose(sandbox_name("t", "r"))
    await command(extension, ("tool:1.0",), "echo after")
    assert [c for _, c in backend.history()] == [
        "curl https://example.com",
        "echo after",
    ]


class Undeletable(FakeSandboxBackend):
    async def delete(self, name):
        if name.endswith("stuck"):
            raise ConnectionError("daemon down")
        await super().delete(name)


async def test_one_failed_delete_never_stops_the_sweep(tmp_path, log):
    backend = Undeletable(tmp_path / "sandboxes")
    for name in ("a-stuck", "b-fine"):
        log.track(name, backend_kind(backend), 10.0)
        await backend.create(name)
    assert await sweep(backend, log, now=100.0) == ["b-fine"]
    assert log.tracked("a-stuck") == "Undeletable"  # left for the next sweep
    assert log.tracked("b-fine") is None


async def test_each_use_moves_the_expiry_so_only_an_idle_sandbox_is_swept(backend, log):
    extension = SandboxExtension(backend, log, ttl_s=100)
    kind = backend_kind(backend)
    await command(extension, ("tool:0.0",), "echo hi")
    first = time.time()
    await asyncio.sleep(0.05)
    await command(extension, ("tool:1.0",), "echo again")  # attached: touched
    assert log.expired(kind, first + 100.01) == []  # its expiry moved past this
    assert log.expired(kind, time.time() + 100) == [sandbox_name("t", "r")]


def test_default_sandbox_idle_ttl(backend, log):
    assert SandboxExtension(backend, log).ttl_s == 86400
