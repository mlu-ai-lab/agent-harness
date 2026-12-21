"""The sandbox block (F7, ADR 0070, ADR 0096): one sandbox per run, and the
contained tool `run_command` that acts in it.

The run's sandbox is named by `sandbox_name`; a resume reattaches to it, and a
sandbox that is gone is rebuilt by replaying the run's `SandboxLog`, with no model
call repeated. No network by default; with `network=True`, `run_command` is a
`write` tool that needs approval. No secret enters the sandbox: nothing here
passes an environment variable or a credential to the backend (K6).

Two stages. `SandboxExtension` (TOOL, inside the ledger) answers `run_command`:
it runs the command in the run's sandbox and logs it once it finished.
`SandboxExtension.reattach` (APPROVAL, the last stage before the ledger) makes
sure the run's sandbox is there for every contained call before the ledger
decides it, so a resume whose first call is the one a kill left `started`
still reattaches or rebuilds, though the ledger answers that call
`unknown_outcome` without running it (X12, X13). Add both; the Harness does.

`sandbox(scope)` is the seam the workspace block (#161) shares: the run's sandbox,
attached or rebuilt as `run_command` gets it. `sweep` and `release` are the
clean-up the Harness runs, and M2's retention job can call `sweep` too.
"""

import asyncio
import logging
import math
import time
from base64 import b64decode, b64encode
from collections.abc import Mapping
from weakref import WeakValueDictionary

from pydantic import JsonValue

from contract.audit import AuditLine, AuditLog
from contract.fence import StaleFence
from contract.sandbox import (
    CommandResult,
    NetworkCommandResult,
    Sandbox,
    SandboxBackend,
    SandboxGone,
    SandboxIndex,
    SandboxLog,
    SandboxUnavailable,
    sandbox_name,
)
from kernel.effects import ToolCall, ToolFailure, ToolSpec
from kernel.ids import RunScope
from kernel.pipeline import Stage
from kernel.ports import ToolContext, ToolPort

_log = logging.getLogger(__name__)

RUN_COMMAND = "run_command"
NOTES = frozenset({"applied"})  # log entries a rebuild skips: they change no sandbox
DEFAULT_IDLE_TTL_S = 86400
COMMAND_TIMEOUT_S = 300.0  # a command past it is stopped and exits 124


def run_command_spec(*, network: bool) -> ToolSpec:
    reach = (
        "It can reach the network, so each command waits for a person's approval."
        if network
        else "It has no network."
    )
    return ToolSpec(
        name=RUN_COMMAND,
        description=(
            "Run a shell command in your sandbox: a Linux machine of your own for"
            f" this run, whose files last between commands. {reach} Returns the"
            f" exit code, stdout and stderr; a command still running after"
            f" {COMMAND_TIMEOUT_S:.0f} seconds is stopped and exits 124."
        ),
        input_schema={
            "type": "object",
            "properties": {"command": {"type": "string", "minLength": 1}},
            "required": ["command"],
            "additionalProperties": False,
        },
        risk="write" if network else "contained",
        requires_approval=network,
    )


def backend_kind(backend: SandboxBackend) -> str:
    """How the index names the backend that holds a sandbox: its class name."""
    return type(backend).__name__


class SandboxExtension:
    """Provides "sandbox" and answers `run_command` (F7).

    `image` is the image the agent file names; the backend decides what runs
    (the Harness builds `DockerSandbox(image=...)` from it), so here it only
    shows in explain(). `ttl_s`: a sandbox whose run never finishes is deleted
    by the sweep once it has been idle this long.
    """

    stage = Stage.TOOL
    provides = frozenset({"sandbox"})

    def __init__(
        self,
        backend: SandboxBackend,
        log: SandboxLog,
        *,
        image: str | None = None,
        network: bool = False,
        ttl_s: float = DEFAULT_IDLE_TTL_S,
    ):
        if not (isinstance(ttl_s, (int, float)) and math.isfinite(ttl_s) and ttl_s > 0):
            raise ValueError("ttl_s must be a finite number of seconds above 0")
        self.backend, self.log = backend, log
        self.audit: AuditLog | None = None
        self.image, self.network, self.ttl_s = image, network, float(ttl_s)
        self.answers = [run_command_spec(network=network)]  # the tools it runs itself
        self.reattach = _Reattach(self)
        # One lock per sandbox name while anyone holds it: a batch's first
        # commands create one sandbox, not one each.
        self._locks: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()
        # What a rebuild found changed, by sandbox name, until a call reports it.
        self._changed: dict[str, str] = {}

    def wrap_tools(self, tools: ToolPort) -> ToolPort:
        return _SandboxTools(self, tools)

    async def sandbox(self, scope: RunScope) -> Sandbox:
        """The run's sandbox, attached by name or created and rebuilt from the log,
        for a call about to act in it (`run_command`, and #161's file tools).

        If a rebuild replayed a command that exited other than it did, the
        rebuilt sandbox stays and the first call after it raises `permanent`,
        naming the commands, without running (ADR 0096).
        """
        box = await self._ensure(scope)
        changed = self._changed.pop(sandbox_name(scope.thread_id, scope.run_id), None)
        if changed:
            raise ToolFailure(
                "permanent",
                "Your sandbox was lost and rebuilt by running your earlier commands"
                f" again, but {changed}. Its files may differ from what you saw."
                " This command did not run: run it again if you still need it.",
            )
        return box

    async def attached(self, scope: RunScope) -> Sandbox:
        """The run's sandbox, attached or rebuilt, for a read that is no call of
        its own (the workspace's patch in an approval request): a rebuild's
        notice of changed commands waits for the next call."""
        return await self._ensure(scope)

    async def _ensure(self, scope: RunScope) -> Sandbox:
        """Attach, or create and replay the log in finish order. The index marks
        the sandbox building until the replay ends, so one a kill left half-built
        is deleted and rebuilt; each use moves its expiry, so the sweep takes
        only a sandbox idle for `ttl_s`."""
        name = sandbox_name(scope.thread_id, scope.run_id)
        lock = self._locks.get(name)
        if lock is None:
            lock = self._locks[name] = asyncio.Lock()
        index = self.log if isinstance(self.log, SandboxIndex) else None
        async with lock:
            try:
                box = await self.backend.attach(name)
            except SandboxGone:
                pass
            else:
                if index is None or not index.building(name):
                    if index is not None:
                        index.touch(name, time.time() + self.ttl_s)
                    return box
                # A kill cut its create or replay short: never use it half-built.
                await self.backend.delete(name)
            if index is not None:  # before it exists, so a kill mid-create
                expires = time.time() + self.ttl_s  # leaves it swept
                index.track(
                    name,
                    backend_kind(self.backend),
                    expires,
                    thread_id=scope.thread_id,
                )
            box = await self.backend.create(name, network=self.network)
            changed = await _replay(
                box, self.log.commands(scope.thread_id, scope.run_id)
            )
            if index is not None:
                index.built(name)
            if changed:
                self._changed[name] = "; ".join(changed)
        return box

    async def command(self, scope: RunScope, command: str) -> JsonValue:
        """`run_command`'s body: run `command` in the run's sandbox, log it once it
        finished, and return its `CommandResult` as JSON."""
        result = await self._command(scope, command)
        return result.model_dump(mode="json")

    async def _command(self, scope: RunScope, command: str) -> CommandResult:
        try:
            box = await self.sandbox(scope)
        except SandboxUnavailable, ToolFailure, StaleFence:
            raise
        except Exception as error:  # the command never reached a sandbox
            raise ToolFailure(
                "retryable",
                f"The sandbox is unavailable: {type(error).__name__}: {error}",
                nothing_sent=True,
            ) from error
        try:
            result = await box.run(command, timeout_s=COMMAND_TIMEOUT_S)
        except SandboxUnavailable:
            raise
        except Exception as error:  # it may have run, and changed the sandbox
            raise ToolFailure(
                "unknown_outcome",
                f"{RUN_COMMAND} raised {type(error).__name__}: {error}",
            ) from error
        if not self.network:  # a networked command is a write: never replayed
            entry = {"op": "run", "command": command, "timeout_s": COMMAND_TIMEOUT_S}
            self.log.append(scope, {**entry, "exit_code": result.exit_code})
        return result


def write_entry(files: Mapping[str, bytes]) -> JsonValue:
    """The log entry for files written into the sandbox (the workspace's copy and
    its file tools' writes, #161): each absolute path and its bytes, base64."""
    return {
        "op": "write",
        "files": {path: b64encode(data).decode() for path, data in files.items()},
    }


def written(entry: JsonValue) -> dict[str, bytes]:
    """The files a `write_entry` holds; empty for any other entry."""
    if not (isinstance(entry, Mapping) and entry.get("op") == "write"):
        return {}
    files = entry.get("files")
    if not isinstance(files, Mapping):
        raise ToolFailure("permanent", f"Can't rebuild the sandbox from {entry!r}")
    return {path: b64decode(str(data)) for path, data in files.items()}


async def _replay(box: Sandbox, entries: list[JsonValue]) -> list[str]:
    """Run the logged commands and write the logged files into a fresh sandbox, in
    log order; what exited differently. Other blocks' notes (`op` neither "run"
    nor "write", such as the workspace's "applied") change no sandbox."""
    changed = []
    for entry in entries:
        op = entry.get("op", "run") if isinstance(entry, Mapping) else None
        if op == "write":
            for path, data in written(entry).items():
                await box.write(path, data)
            continue
        if op in NOTES:
            continue
        command = entry.get("command") if isinstance(entry, Mapping) else None
        timeout_s = entry.get("timeout_s") if isinstance(entry, Mapping) else None
        saved = entry.get("exit_code") if isinstance(entry, Mapping) else None
        if not (isinstance(command, str) and isinstance(timeout_s, (int, float))):
            raise ToolFailure("permanent", f"Can't rebuild the sandbox from {entry!r}")
        result: CommandResult = await box.run(command, timeout_s=timeout_s)
        if result.exit_code != saved:
            changed.append(f"`{command}` exited {result.exit_code}, not {saved}")
    return changed


class _SandboxTools(ToolPort):
    """Answers `run_command` in the run's sandbox; passes every other call on."""

    def __init__(self, extension: SandboxExtension, inner: ToolPort):
        self.extension, self.inner = extension, inner

    async def run(self, call: ToolCall, ctx: ToolContext) -> JsonValue:
        if call.name != RUN_COMMAND:
            return await self.inner.run(call, ctx)
        result = await self.extension._command(ctx.scope, str(call.args["command"]))
        audit = self.extension.audit
        if audit is not None and isinstance(result, NetworkCommandResult):
            for domain in result.refused_domains:
                try:
                    await asyncio.to_thread(
                        audit.write,
                        AuditLine(
                            at=time.time(),
                            who=ctx.run_context.user_id,
                            tenant_id=ctx.run_context.tenant_id,
                            action="sandbox_network",
                            thread_id=ctx.scope.thread_id,
                            run_id=ctx.scope.run_id,
                            outcome="refused",
                            detail={"domain": domain},
                        ),
                    )
                except Exception:
                    _log.exception("Could not audit sandbox network refusal")
        return result.model_dump(mode="json")


class _Reattach:
    """The stage before the ledger: the run's sandbox, attached or rebuilt, for
    every contained call and `run_command` before the ledger decides them."""

    stage = Stage.APPROVAL  # its wrapper sits just outside the ledger's
    provides: frozenset[str] = frozenset()

    def __init__(self, extension: SandboxExtension):
        self.extension = extension

    def wrap_tools(self, tools: ToolPort) -> ToolPort:
        return _ReattachedTools(self.extension, tools)


class _ReattachedTools(ToolPort):
    def __init__(self, extension: SandboxExtension, inner: ToolPort):
        self.extension, self.inner = extension, inner

    async def run(self, call: ToolCall, ctx: ToolContext) -> JsonValue:
        if ctx.spec.risk == "contained" or call.name == RUN_COMMAND:
            try:
                await self.extension._ensure(ctx.scope)
            except StaleFence:
                raise
            except Exception:
                # Best effort, and it never answers the call: the ledger below
                # answers a call it holds, and a call that runs gets the sandbox
                # again and reports why not, or what its rebuild changed.
                pass
        return await self.inner.run(call, ctx)


async def release(
    backend: SandboxBackend, index: SandboxIndex, thread_id: str, run_id: str
) -> None:
    """A finished run's sandbox: deleted if `backend` holds it, then forgotten."""
    name = sandbox_name(thread_id, run_id)
    if index.tracked(name) == backend_kind(backend):
        await backend.delete(name)
        index.untrack(name)


async def sweep(
    backend: SandboxBackend, index: SandboxIndex, *, now: float
) -> list[str]:
    """Delete the expired sandboxes `backend` holds; returns those it deleted. The
    Harness runs it when it starts a run; M2's retention job can run it too."""
    deleted = []
    for name in index.expired(backend_kind(backend), now):
        try:
            await backend.delete(name)
        except Exception:  # stays tracked: the next sweep tries again
            _log.warning("Can't delete sandbox %s; the next sweep retries", name)
            continue
        index.untrack(name)
        deleted.append(name)
    return deleted
