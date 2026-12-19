"""The workspace block (F2, ADR 0071, ADR 0104): the agent edits a copy of its folder
inside the run's sandbox, with contained file tools, and `apply_changes`
(irreversible, needs approval) writes the copy's changes to the real files once, as
a patch.

The copy. Before the run's first contained call, every regular file of the folder
(no `.git`, no symlinks) is written under `/workspace` in the run's sandbox and
logged in the `SandboxLog` as one `write` entry marked `copy`: the log holds what
the copy started as, so a rebuilt sandbox gets it back, and the patch has its
baseline. The file tools are Harness `FileSystem`'s (`OpenFiles`), on the copy
only; each call's writes are logged once it returns, as `run_command` is.

The patch. `apply_changes`'s approval request shows the patch from the baseline to
the copy as it is when asked (`shown`, read in the host's ask step through
`ShowsArgs`), so its hash covers the patch, and a patch that changed before the
answer is asked again (invariant 7). The call applies the patch only if it still
hashes to what the human approved, and only to real files that still hold the
baseline: a real file changed since the copy fails it as `permanent`, naming the
file, and nothing is written. Once applied, an `applied` note in the log moves the
baseline, so a later patch holds only later changes.
"""

import asyncio
import difflib
import os
from base64 import b64decode, b64encode
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from hashlib import sha256
from pathlib import Path
from weakref import WeakValueDictionary

from pydantic import JsonValue

from contract.approvals import ApprovalStore, args_hash
from contract.fence import StaleFence
from contract.sandbox import CommandResult, Sandbox, sandbox_name
from contract.workspace import COPY_ROOT, OpenFiles
from features.sandbox import RUN_COMMAND, SandboxExtension, write_entry, written
from kernel.effects import ApprovalRequest, Decision, ToolCall, ToolFailure, ToolSpec
from kernel.ids import RunScope
from kernel.pipeline import Stage
from kernel.ports import ToolContext, ToolPort

APPLY_CHANGES = "apply_changes"
PATCH = "patch"  # the argument apply_changes's approval request shows
FILE_TOOLS = frozenset(
    {
        "read_file",
        "write_file",
        "edit_file",
        "list_directory",
        "search_files",
        "find_files",
    }
)
SKIPPED = frozenset({".git"})  # folders the copy leaves out
DEFAULT_SNAPSHOT_MAX_BYTES = 16 * 1024 * 1024
COPY = ("workspace",)  # the log scope of the copy, under the run
NO_CHANGES = "No changes: the workspace copy matches the real folder.\n"


def apply_changes_spec() -> ToolSpec:
    return ToolSpec(
        name=APPLY_CHANGES,
        description=(
            "Apply the changes you made in your workspace copy to the real folder,"
            " as one patch. A person sees the patch and approves it first; once"
            " applied, the real files hold your changes. Call it when your work"
            " is done and checked."
        ),
        input_schema={
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
        risk="irreversible",
        requires_approval=True,
    )


def workspace_specs(file_tools: Sequence[ToolSpec]) -> list[ToolSpec]:
    """The tools `workspace:` gives an agent: the file tools as `contained` tools
    on its copy, and `apply_changes`."""
    copy = (
        " Paths are relative to your workspace: a copy of the project in your sandbox."
    )
    specs = [
        spec.model_copy(
            update={
                "risk": "contained",
                "requires_approval": False,
                "description": spec.description + copy,
            }
        )
        for spec in file_tools
    ]
    return [*specs, apply_changes_spec()]


@dataclass
class _State:
    """What the log says about a run's copy."""

    copied: bool = False
    baseline: dict[str, bytes] = field(default_factory=dict)  # by relative path
    files: set[str] = field(default_factory=set)  # copied or written


@dataclass(frozen=True)
class _Change:
    path: str  # relative to the folder
    before: bytes | None  # None: no such file
    after: bytes | None


class _SnapshotTooLarge(ToolFailure):
    def __init__(self, max_bytes: int):
        super().__init__(
            "permanent",
            f"The workspace snapshot exceeds max_bytes={max_bytes}. Choose a smaller"
            " folder or increase the workspace snapshot limit in the agent file.",
        )


class WorkspaceExtension:
    """Provides "workspace": answers the file tools on the copy and `apply_changes`
    (TOOL stage), and shows `apply_changes`'s patch in its approval request.

    `sandbox` is the agent's SandboxExtension, whose run sandbox holds the copy;
    `files` opens the file tools on it; `approvals` is the store an approved
    patch's decision is read back from before it applies. Add `copy_in` too, the
    stage that copies the folder in before the ledger decides any contained call;
    the Harness does.
    """

    stage = Stage.TOOL
    provides = frozenset({"workspace"})
    shows: Mapping[str, str] = {APPLY_CHANGES: PATCH}

    def __init__(
        self,
        folder: Path | str,
        *,
        sandbox: SandboxExtension,
        files: OpenFiles,
        approvals: ApprovalStore | None = None,
        max_bytes: int = DEFAULT_SNAPSHOT_MAX_BYTES,
    ):
        self.folder = Path(folder).resolve()
        if not self.folder.is_dir():
            raise ValueError(f"workspace: {self.folder} is not a folder")
        self.sandbox, self.files, self.approvals = sandbox, files, approvals
        if type(max_bytes) is not int or max_bytes < 1:
            raise ValueError("workspace max_bytes must be a positive integer")
        self.max_bytes = max_bytes
        self.copy_in = _CopyIn(self)
        self._locks: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()

    def wrap_tools(self, tools: ToolPort) -> ToolPort:
        return _WorkspaceTools(self, tools)

    # ---- the copy

    def _state(self, scope: RunScope, *, skip: tuple[str, ...] = ()) -> _State:
        """The copy's baseline and files, read from the run's log; `skip`: the
        path of a call whose own `applied` note is left out."""
        state = _State()
        for entry in self.sandbox.log.commands(scope.thread_id, scope.run_id):
            if not isinstance(entry, Mapping):
                continue
            if entry.get("op") == "write":
                files = {_relative(path): data for path, data in written(entry).items()}
                if entry.get("copy"):
                    state.copied, state.baseline = True, dict(files)
                state.files |= files.keys()
            elif entry.get("op") == "applied" and entry.get("call") != "/".join(skip):
                applied = entry.get("files")
                for path, data in (
                    applied if isinstance(applied, Mapping) else {}
                ).items():
                    if data is None:
                        state.baseline.pop(path, None)
                    else:
                        state.baseline[path] = b64decode(str(data))
        return state

    async def copy(self, scope: RunScope, box: Sandbox) -> None:
        """Copy the folder into the run's sandbox, once per run: the log says
        whether it is there. A kill mid-copy logs nothing, so the next call copies
        again over what it left."""
        name = sandbox_name(scope.thread_id, scope.run_id)
        lock = self._locks.get(name)
        if lock is None:
            lock = self._locks[name] = asyncio.Lock()
        async with lock:
            if self._state(scope).copied:
                return
            files = {f"{COPY_ROOT}/{path}": data for path, data in self._read().items()}
            for path, data in files.items():
                await box.write(path, data)
            entry = write_entry(files)
            assert isinstance(entry, dict)
            copy_scope = RunScope(
                thread_id=scope.thread_id, run_id=scope.run_id, path=COPY
            )
            self.sandbox.log.append(copy_scope, {**entry, "copy": True})

    def _read(self) -> dict[str, bytes]:
        """Read the initial snapshot and check its size before any sandbox write."""
        found = {}
        remaining = self.max_bytes
        for dirpath, dirnames, filenames in os.walk(self.folder):
            dirnames[:] = sorted(d for d in dirnames if d not in SKIPPED)
            for name in sorted(filenames):
                path = Path(dirpath) / name
                if path.is_file() and not path.is_symlink():
                    with path.open("rb") as source:
                        data = bytearray()
                        while chunk := source.read(min(remaining + 1, 1024 * 1024)):
                            if len(chunk) > remaining:
                                raise _SnapshotTooLarge(self.max_bytes)
                            data.extend(chunk)
                            remaining -= len(chunk)
                    found[path.relative_to(self.folder).as_posix()] = bytes(data)
        return found

    async def _box(self, scope: RunScope) -> Sandbox:
        """The run's sandbox with the copy in it, for a call about to act on it."""
        try:
            box = await self.sandbox.sandbox(scope)
            await self.copy(scope, box)
        except ToolFailure, StaleFence:
            raise
        except Exception as error:  # nothing reached the copy
            raise ToolFailure(
                "retryable",
                f"The sandbox is unavailable: {type(error).__name__}: {error}",
                nothing_sent=True,
            ) from error
        return box

    # ---- the file tools

    async def file_tool(self, call: ToolCall, ctx: ToolContext) -> JsonValue:
        """A file tool on the copy; its writes are logged once it returns."""
        box = _Recording(await self._box(ctx.scope))
        tools = self.files(box, self._state(ctx.scope).files)
        try:
            return await tools.call(call.name, call.args)
        except ToolFailure, StaleFence:
            raise
        except Exception as error:
            if box.writes:  # it may have changed the copy
                raise ToolFailure(
                    "unknown_outcome",
                    f"{call.name} raised {type(error).__name__}: {error}",
                ) from error
            raise ToolFailure(
                "retryable",
                f"{call.name} raised {type(error).__name__}: {error}",
                nothing_sent=True,
            ) from error
        finally:
            if box.writes:  # what the copy holds now, for a rebuild
                self.sandbox.log.append(ctx.scope, write_entry(box.writes))

    # ---- the patch

    async def _changes(self, scope: RunScope, box: Sandbox) -> list[_Change]:
        """The copy's changes since its baseline, by path, for the call at `scope`."""
        state = self._state(scope, skip=scope.path)
        changes = []
        for path in sorted(state.files | state.baseline.keys()):
            before = state.baseline.get(path)
            try:
                after = await box.read(f"{COPY_ROOT}/{path}")
            except FileNotFoundError:
                after = None
            if after != before:
                changes.append(_Change(path, before, after))
        return changes

    async def shown(self, request: ApprovalRequest) -> JsonValue:
        """`apply_changes`'s patch as its approval request shows it (ShowsArgs),
        read from the run's sandbox in the host's ask step."""
        box = await self.sandbox.attached(request.scope)
        await self.copy(request.scope, box)
        return patch(await self._changes(request.scope, box))

    async def apply(self, ctx: ToolContext) -> JsonValue:
        """`apply_changes`'s body: the approved patch, written to the real files."""
        box = await self._box(ctx.scope)
        changes = await self._changes(ctx.scope, box)
        shown = patch(changes)
        if self.approvals is not None:
            decision = self.approvals.get(ctx.scope)
            approved = args_hash(APPLY_CHANGES, {PATCH: shown})
            if not isinstance(decision, Decision) or decision.args_hash != approved:
                raise ToolFailure(
                    "permanent",
                    "The changes in your workspace are not the ones approved, so"
                    " nothing was applied. Call apply_changes again to ask for"
                    " approval of the changes as they are now.",
                )
        if not changes:
            return NO_CHANGES
        changed = [c.path for c in changes if self._real(c.path) != c.before]
        if changed:
            raise ToolFailure(
                "permanent",
                f"Nothing was applied: {', '.join(changed)} changed in the real folder"
                " since your workspace was copied, and applying would overwrite"
                " that change. Your changes are still in your workspace.",
            )
        for change in changes:
            self._write(change)
        note: dict[str, JsonValue] = {
            path: None if data is None else b64encode(data).decode()
            for path, data in ((c.path, c.after) for c in changes)
        }
        self.sandbox.log.append(
            ctx.scope,
            {"op": "applied", "call": "/".join(ctx.scope.path), "files": note},
        )
        return f"Applied the patch to {len(changes)} files: " + ", ".join(
            c.path for c in changes
        )

    def _target(self, path: str) -> Path | None:
        """The real file at `path`, or None when it would lie outside the folder."""
        target = self.folder / path
        if not Path(os.path.realpath(target)).is_relative_to(self.folder):
            return None
        return target

    def _real(self, path: str) -> bytes | bool | None:
        """The real file's bytes, None when there is none, False when it can't be
        written (outside the folder, or not a file)."""
        target = self._target(path)
        if target is None or target.is_symlink() or target.is_dir():
            return False
        return target.read_bytes() if target.exists() else None

    def _write(self, change: _Change) -> None:
        target = self._target(change.path)
        assert target is not None  # checked by _real
        if change.after is None:
            target.unlink(missing_ok=True)
            return
        target.parent.mkdir(parents=True, exist_ok=True)
        partial = target.with_name(f".{target.name}.apply-changes")
        partial.write_bytes(change.after)
        os.replace(partial, target)


def _relative(path: str) -> str:
    return path.removeprefix(COPY_ROOT + "/")


def patch(changes: Sequence[_Change]) -> str:
    """The changes as a unified diff, text files line by line; a binary file by
    its content hashes, so the patch still names exact bytes."""
    if not changes:
        return NO_CHANGES
    return "".join(_diff(change) for change in changes)


def _diff(change: _Change) -> str:
    old = "/dev/null" if change.before is None else f"a/{change.path}"
    new = "/dev/null" if change.after is None else f"b/{change.path}"
    try:
        before = _lines((change.before or b"").decode())
        after = _lines((change.after or b"").decode())
    except UnicodeDecodeError:
        return f"Binary file {change.path}: {_digest(change.before)} -> {_digest(change.after)}\n"
    lines = list(difflib.unified_diff(before, after, old, new))
    out = []
    for line in lines:
        out.append(
            line if line.endswith("\n") else line + "\n\\ No newline at end of file\n"
        )
    return "".join(out) or f"File {change.path}: only its mode or name changed\n"


def _lines(text: str) -> list[str]:
    """Lines split on \\n only, each keeping its \\n, as `git diff` counts them."""
    lines = text.split("\n")
    last = lines.pop()
    return [line + "\n" for line in lines] + ([last] if last else [])


def _digest(data: bytes | None) -> str:
    return "none" if data is None else "sha256:" + sha256(data).hexdigest()


class _Recording(Sandbox):
    """The run's sandbox, remembering what a file tool wrote."""

    def __init__(self, box: Sandbox):
        self.box, self.name = box, box.name
        self.writes: dict[str, bytes] = {}

    async def run(
        self, command: str, *, timeout_s: float | None = None
    ) -> CommandResult:
        return await self.box.run(command, timeout_s=timeout_s)

    async def read(self, path: str) -> bytes:
        return await self.box.read(path)

    async def write(self, path: str, data: bytes) -> None:
        await self.box.write(path, data)
        self.writes[path] = data


class _WorkspaceTools(ToolPort):
    """Answers the file tools and `apply_changes`; passes every other call on."""

    def __init__(self, extension: WorkspaceExtension, inner: ToolPort):
        self.extension, self.inner = extension, inner

    async def run(self, call: ToolCall, ctx: ToolContext) -> JsonValue:
        if call.name in FILE_TOOLS:
            return await self.extension.file_tool(call, ctx)
        if call.name == APPLY_CHANGES:
            return await self.extension.apply(ctx)
        return await self.inner.run(call, ctx)


class _CopyIn:
    """The stage before the ledger: the folder copied into the run's sandbox before
    any contained call is decided, so `run_command` finds it too."""

    stage = Stage.APPROVAL
    provides: frozenset[str] = frozenset()

    def __init__(self, extension: WorkspaceExtension):
        self.extension = extension

    def wrap_tools(self, tools: ToolPort) -> ToolPort:
        return _CopiedTools(self.extension, tools)


class _CopiedTools(ToolPort):
    def __init__(self, extension: WorkspaceExtension, inner: ToolPort):
        self.extension, self.inner = extension, inner

    async def run(self, call: ToolCall, ctx: ToolContext) -> JsonValue:
        if ctx.spec.risk == "contained" or call.name == RUN_COMMAND:
            try:
                box = await self.extension.sandbox.attached(ctx.scope)
                await self.extension.copy(ctx.scope, box)
            except StaleFence, _SnapshotTooLarge:
                raise
            except Exception:
                # Best effort, as the reattach stage: a file tool copies again and
                # reports why not; the ledger below answers a call it holds.
                pass
        return await self.inner.run(call, ctx)
