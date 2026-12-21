"""OSB-C1–C4: the native backend and the existing sandbox log (F7)."""

import shutil
import sys
from pathlib import Path
from shlex import quote

import pytest

from contract.ledger import LedgerExtension
from contract.sandbox import Sandbox, SandboxGone, sandbox_name
from contract.sqlite import SQLiteLedgerStore, SQLiteSandboxLog
from features.sandbox import RUN_COMMAND, SandboxExtension
from kernel.effects import ToolCall, ToolFailure
from kernel.ids import RunScope, idempotency_key
from kernel.ports import ToolContext
from ports.os_sandbox import OsSandbox

THREAD = "native-contract"
RUN = "first"
NAME = sandbox_name(THREAD, RUN)
OTHER = sandbox_name(THREAD, "second")


@pytest.fixture
async def native(tmp_path):
    root = tmp_path / "sandboxes"
    backend = OsSandbox(root)
    try:
        yield backend, root
    finally:
        await backend.delete(NAME)
        await backend.delete(OTHER)


async def scratch(box: Sandbox, root: Path) -> Path:
    result = await box.run("pwd -P")
    assert result.exit_code == 0, result.stderr
    path = Path(result.stdout.strip())
    assert path.is_dir() and path.is_relative_to(root.resolve())
    assert path != root.resolve()
    return path


@pytest.mark.xfail(
    sys.platform not in ("linux", "darwin"),
    strict=True,
    reason="#470",
    raises=NotImplementedError,
)
async def test_OSB_C1_commands_and_files_are_isolated(native, tmp_path):
    backend, root = native
    box = await backend.create(NAME)
    other = await backend.create(OTHER)
    assert box.name == NAME
    data = b"one\n\x00\xff"
    await box.write("data.bin", data)
    assert await box.read("data.bin") == data

    result = await box.run("printf 'changed' > data.bin && cat data.bin")
    assert (result.exit_code, result.stdout) == (0, "changed")
    assert await box.read("data.bin") == b"changed"
    failed = await box.run("printf 'example error' >&2; exit 7")
    assert failed.exit_code == 7 and "example error" in failed.stderr

    private = await scratch(box, root)
    other_private = await scratch(other, root)
    assert private != other_private
    peer_bytes = b"other run"
    await other.write("data.bin", peer_bytes)
    host = tmp_path / "host.txt"
    host_bytes = b"host fixture"
    host.write_bytes(host_bytes)

    # Seatbelt rejects the write. On Linux, a read-denied directory can be
    # replaced by a private writable tmpfs, so a write can succeed there.
    if sys.platform == "linux":
        read = await box.run(f"cat {quote(str(host.resolve()))}")
        assert read.exit_code != 0 and read.stdout == "", (
            f"host read returned exit {read.exit_code} with stdout {read.stdout!r}"
        )
    for target in (host.resolve(), other_private / "data.bin"):
        denied = await box.run(f"printf 'changed' > {quote(str(target))}")
        if sys.platform == "darwin":
            assert denied.exit_code != 0
        context = f"write to {target} returned exit {denied.exit_code}"
        assert host.read_bytes() == host_bytes, f"{context} and changed the host file"
        assert await other.read("data.bin") == peer_bytes, (
            f"{context} and changed the peer sandbox file"
        )

    await backend.delete(NAME)
    await backend.delete(NAME)
    with pytest.raises(SandboxGone):
        await backend.attach(NAME)


async def test_OSB_C2_fresh_backend_reattaches_without_replaying(native):
    backend, root = native
    box = await backend.create(NAME)
    await box.write("token", b"from the file port")
    assert (await box.run("printf 'finished\n' >> history")).exit_code == 0
    path = await scratch(box, root)

    again = await OsSandbox(root).attach(NAME)
    assert again.name == NAME
    assert await scratch(again, root) == path
    assert await again.read("token") == b"from the file port"
    assert await again.read("history") == b"finished\n"


class UnusedTool:
    async def run(self, call, ctx):
        pytest.fail(f"SandboxExtension did not handle {call.name}")


def run_command(extension, ledger):
    tools = extension.reattach.wrap_tools(
        ledger.wrap_tools(extension.wrap_tools(UnusedTool()))
    )
    [spec] = extension.answers

    async def run(number: int, command: str):
        step = f"tool:{number}.0"
        scope = RunScope(thread_id=THREAD, run_id=RUN, path=(step,))
        ctx = ToolContext(
            scope=scope, idempotency_key=idempotency_key(scope), attempt=1, spec=spec
        )
        return await tools.run(
            ToolCall(id=step, name=RUN_COMMAND, args={"command": command}), ctx
        )

    return run


def stores(tmp_path):
    database = tmp_path / "sandbox.sqlite"
    return SQLiteSandboxLog(database), LedgerExtension(SQLiteLedgerStore(database))


async def test_OSB_C3_missing_scratch_is_rebuilt_in_log_order(native, tmp_path):
    backend, root = native
    log, ledger = stores(tmp_path)
    run = run_command(SandboxExtension(backend, log), ledger)
    assert (await run(0, "printf 'a' >> history"))["exit_code"] == 0
    assert (await run(1, "printf 'b' >> history"))["exit_code"] == 0
    box = await backend.attach(NAME)
    await box.write("unlogged", b"lost")
    path = await scratch(box, root)
    shutil.rmtree(path)

    fresh = OsSandbox(root)
    with pytest.raises(SandboxGone):
        await fresh.attach(NAME)
    resumed = run_command(SandboxExtension(fresh, log), ledger)
    result = await resumed(2, "test ! -e unlogged && cat history")
    assert (result["exit_code"], result["stdout"]) == (0, "ab")


async def test_OSB_C4_rebuild_exit_mismatch_rejects_one_new_call(native, tmp_path):
    backend, root = native
    log, ledger = stores(tmp_path)
    run = run_command(SandboxExtension(backend, log), ledger)
    assert (await run(0, "printf 'kept' > history"))["exit_code"] == 0
    box = await backend.attach(NAME)
    await box.write("unlogged", b"saved answer")
    mismatch = "cat unlogged"
    saved = await run(1, mismatch)
    assert (saved["exit_code"], saved["stdout"]) == (0, "saved answer")
    shutil.rmtree(await scratch(box, root))

    fresh = OsSandbox(root)
    resumed = run_command(SandboxExtension(fresh, log), ledger)
    # A ledger hit can trigger a rebuild but must still return its saved value.
    assert await resumed(1, mismatch) == saved
    with pytest.raises(ToolFailure) as failure:
        await resumed(2, "printf 'must not run' > unexpected")
    assert failure.value.kind == "permanent"
    assert mismatch in str(failure.value)
    result = await resumed(3, "test ! -e unexpected && cat history")
    assert (result["exit_code"], result["stdout"]) == (0, "kept")
    assert await resumed(1, mismatch) == saved
