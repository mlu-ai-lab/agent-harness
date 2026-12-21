"""Every pydantic-ai-harness adapter (ADR 0069): the one module that imports
`pydantic_ai_harness` (invariant 1, G2), and the one that imports `e2b`, which
the E2B sandbox needs for metadata Harness's backend doesn't set. Each block
adds its section here.

Harness pieces run inside our saved steps, never inside Pydantic AI's agent loop.
When a piece needs Pydantic AI messages, `ports/model.py` converts our `Msg`
(`to_pydantic_ai`, `from_pydantic_ai`); this module never imports `pydantic_ai`.
"""

import asyncio
import dataclasses
import hashlib
import json
import logging
import os
import posixpath
import re
import shutil
import time
from collections import OrderedDict
from collections.abc import (
    Awaitable,
    Callable,
    Collection,
    Coroutine,
    Generator,
    Mapping,
    Sequence,
)
from contextlib import closing, contextmanager, suppress
from dataclasses import dataclass
from datetime import timedelta
from functools import partial
from importlib.metadata import version
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, JsonValue

from contract.memory import (
    MAX_TEXT,
    PIN_LIMIT,
    MemoryHit,
    MemoryProvider,
    ranked,
    scope_tenant,
)
from contract.messages import Msg
from contract.migrations import migrate
from contract.observer import Observer, RunInfo
from contract.sandbox import CommandResult, Sandbox, SandboxBackend, SandboxGone
from contract.spend import SpendEntry, SpendStore, Spent
from contract.sqlite import connect
from contract.sqlite import migrations as sqlite_migrations
from contract.workspace import COPY_ROOT, FileTools
from kernel.effects import (
    ApprovalRequest,
    CallLLM,
    Choice,
    Decision,
    Effect,
    EffectResult,
    Question,
    ToolFailure,
    ToolSpec,
    Usage,
)
from kernel.observer import EffectContext
from kernel.ports import Finished, RunStatus
from ports.model import (
    CACHE_USAGE,
    file_entry,
    from_pydantic_ai,
    to_pydantic_ai,
    tool_refusal,
    trim_request,
    without_notes,
    workspace,
    workspace_gone,
    workspace_ref,
)
from ports.postgres import SpendPool

if TYPE_CHECKING:
    from ports.postgres import Pool

from contract.extras import MissingExtra, extra_imports

with extra_imports("blocks"):
    import pydantic_ai_harness  # noqa: F401  # the pinned library each block's adapter borrows from
    from pydantic_ai_harness._unicode_fold import MAX_ADDED_CHARS
    from pydantic_ai_harness.compaction import (
        ClampOversizedMessages,
        ClearToolResults,
        DeduplicateFileReads,
    )
    from pydantic_ai_harness.docker_container import (
        DockerContainer,
        DockerContainerBackend,
    )
    from pydantic_ai_harness.file_system import FileSystem, FileSystemToolset
    from pydantic_ai_harness.guardrails.detectors import (
        DEFAULT_PII_PATTERNS,
        DEFAULT_SECRET_PATTERNS,
        _compile,
        _redactor,
    )
    from pydantic_ai_harness.memory import (
        MemoryConflictError,
        MemoryOperation,
        PostgresMemoryStore,
        SqliteMemoryStore,
    )
    from pydantic_ai_harness.spend_limits import (
        BatchSpendStore,
        InMemorySpendStore,
        PostgresSpendStore,
    )
    from pydantic_ai_harness.spend_limits import (
        SpendEntry as HarnessSpendEntry,
    )
    from pydantic_ai_harness.spend_limits import (
        Spent as HarnessSpent,
    )
    from pydantic_ai_harness.tool_output_limits import Band, Spill
    from pydantic_ai_harness.tool_output_limits._capability import _select_action
    from pydantic_ai_harness.tool_output_limits._payload import measure
    from pydantic_ai_harness.warn_on_cache_busts._capability import (
        MIN_MISSED_RATIO,
        MIN_MISSED_TOKENS,
    )

# The release the blocks are written and pinned against (ADR 0069).
HARNESS_VERSION = "0.82.0"


def check_version(installed: str) -> None:
    """Refuse a pydantic-ai-harness other than the pinned release: the blocks'
    pinned results (H1–H4) hold only for it."""
    if installed != HARNESS_VERSION:
        raise ImportError(
            f"ports/harness.py needs pydantic-ai-harness {HARNESS_VERSION}, "
            f"found {installed}; run `just setup`"
        )


check_version(version("pydantic-ai-harness"))

# ---- Sandbox (F7, #160): Harness DockerContainerBackend and E2BSandboxBackend
#
# Both backends name their sandboxes themselves, so each keeps our name another
# way (ADR 0096). Docker: Harness creates the container as it always does (its
# keep-alive, process limit and PID tmpfs), with our name as a label, and we
# rename it to the name; a kill between the two leaves a labelled container that
# `delete` removes. E2B: the name is metadata, and `attach` looks it up. Neither
# passes an environment variable or a file in: no secret enters (K6).

SANDBOX_LABEL = (
    "agent-harness.sandbox"  # the sandbox's name, on every sandbox we create
)
DEFAULT_IMAGE = "python:3.14.2-alpine3.23"  # small, pinned, and has Python (ADR 0077)
TIMED_OUT = 124  # a stopped command's exit code, as coreutils' `timeout` reports it


class _Box(Sandbox):
    """A run sandbox over a Harness workspace backend: a command runs in `sh -c`,
    and files go through the backend's file API or, without one, through commands."""

    def __init__(self, name: str, backend: object):
        self.name = name
        self.workspace = workspace(backend)

    async def run(
        self, command: str, *, timeout_s: float | None = None
    ) -> CommandResult:
        try:
            done = await self.workspace.run(command, shell=True, timeout=timeout_s)
        except TimeoutError as error:  # the backend stopped it; its output so far
            stderr = getattr(error, "stderr", "")
            return CommandResult(
                exit_code=TIMED_OUT,
                stdout=getattr(error, "stdout", ""),
                stderr=f"{stderr}\n[stopped after {timeout_s:g} seconds]".lstrip("\n"),
            )
        except Exception as error:
            if workspace_gone(error):
                raise SandboxGone(self.name) from error
            raise
        return CommandResult(
            exit_code=done.exit_code, stdout=done.stdout, stderr=done.stderr
        )

    async def write(self, path: str, data: bytes) -> None:
        await self.workspace.write_bytes(path, data)

    async def read(self, path: str) -> bytes:
        return await self.workspace.read_bytes(path)


async def _checked(name: str, backend: object) -> _Box:
    """The box for `backend`, once it has reached its workspace; SandboxGone if gone."""
    box = _Box(name, backend)
    try:
        await box.workspace.working_dir()  # attaches, and starts a stopped container
    except Exception as error:
        if workspace_gone(error):
            raise SandboxGone(name) from error
        raise
    return box


class DockerSandbox(SandboxBackend):
    """Run sandboxes as Docker containers named by `sandbox_name`; no network
    unless `create(network=True)`. `image` None: the backend's default image."""

    def __init__(self, *, image: str | None = None):
        self.image = image or DEFAULT_IMAGE
        self._harness = DockerContainer(image=self.image)  # attaches and removes by ref
        self._docker = shutil.which("docker") or "docker"

    async def attach(self, name: str) -> Sandbox:
        return await _checked(
            name, self._harness.backend(workspace_ref("docker", name))
        )

    async def create(self, name: str, *, network: bool = False) -> Sandbox:
        backend = DockerContainerBackend(
            image=self.image,
            allow_internet_access=network,
            docker_args=["--label", f"{SANDBOX_LABEL}={name}"],
        )
        await backend.working_dir()  # creates the container, named at random
        assert backend.ref is not None  # set as soon as a create returns
        created = backend.ref.id
        code, _, stderr = await self._cli("rename", created, name)
        if code != 0:
            await self._harness.destroy(workspace_ref("docker", created))
            raise FileExistsError(f"can't name the sandbox {name!r}: {stderr.strip()}")
        return await self.attach(name)

    async def delete(self, name: str) -> None:
        """The container called `name`, and any a kill left with its label."""
        _, listed, _ = await self._cli(
            "ps", "--all", "--quiet", "--filter", f"label={SANDBOX_LABEL}={name}"
        )
        for container in {name, *listed.split()}:
            await self._harness.destroy(workspace_ref("docker", container))

    async def _cli(self, *args: str) -> tuple[int, str, str]:
        process = await asyncio.create_subprocess_exec(
            self._docker,
            *args,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        out, err = await process.communicate()
        assert process.returncode is not None
        return process.returncode, out.decode(), err.decode()


E2B_LIFETIME_S = 3600  # E2B kills a sandbox after it: the most its Hobby plan allows


class E2BSandbox(SandboxBackend):
    """Run sandboxes on E2B; the key is E2B_API_KEY, from Doppler.

    E2B names a sandbox by id, so the name is its metadata. A sandbox lives at
    most `E2B_LIFETIME_S` and is then killed by E2B itself: a run paused longer
    gets a rebuilt one (option D). `template` None: E2B's default template.
    """

    def __init__(self, *, template: str | None = None):
        self.template = template
        with extra_imports("sandbox"):
            from pydantic_ai_harness.e2b_sandbox import E2BSandbox as HarnessE2B

        self._harness = HarnessE2B(template=template)  # attaches and kills by ref

    async def _ids(self, name: str) -> list[str]:
        with extra_imports("sandbox"):
            import e2b

        query = e2b.SandboxQuery(metadata={SANDBOX_LABEL: name})
        pages = e2b.AsyncSandbox.list(query=query)
        ids: list[str] = []
        while pages.has_next:
            ids += [info.sandbox_id for info in await pages.next_items()]
        return ids

    async def attach(self, name: str) -> Sandbox:
        ids = await self._ids(name)
        if not ids:
            raise SandboxGone(name)
        return await _checked(name, self._harness.backend(workspace_ref("e2b", ids[0])))

    async def create(self, name: str, *, network: bool = False) -> Sandbox:
        if await self._ids(name):
            raise FileExistsError(f"a sandbox called {name!r} exists")
        with extra_imports("sandbox"):
            import e2b

        sandbox = await e2b.AsyncSandbox.create(
            template=self.template,
            timeout=E2B_LIFETIME_S,
            metadata={SANDBOX_LABEL: name},
            allow_internet_access=network,
        )
        with extra_imports("sandbox"):
            from pydantic_ai_harness.e2b_sandbox import E2BSandboxBackend

        backend = E2BSandboxBackend(sandbox=sandbox, allow_internet_access=network)
        return await _checked(name, backend)

    async def delete(self, name: str) -> None:
        for sandbox_id in await self._ids(name):
            await self._harness.destroy(workspace_ref("e2b", sandbox_id))


# ---- Workspace (F2, #161): Harness FileSystem with its path patterns
#
# Harness's `FileSystemToolset` does every check (the path resolved and kept
# inside the folder, the allow, deny and read-only patterns, binary files,
# paging) and works on a Pydantic AI workspace backend. Ours are filesystem-only
# (no commands, so searches walk files in Python) and show the folder at
# `/workspace` whatever it is, so results and refusals never name a host path:
# `_LocalFiles` for a folder on this machine, `_SandboxFiles` for the
# workspace's copy in a run sandbox (ADR 0104).

FILE_TOOLS = (
    "read_file",
    "write_file",
    "edit_file",
    "list_directory",
    "search_files",
    "find_files",
)
_WRITES = frozenset({"write_file", "edit_file"})
_DESCRIPTIONS = {
    "read_file": "Read a text file, given its path relative to the folder: a header"
    " with its line count and content hash, then its lines. offset (1-indexed) and"
    " limit page through a long file.",
    "write_file": "Create or overwrite a text file. With expected_hash, the write is"
    " refused when the file changed since you read that hash.",
    "edit_file": "Replace old_text with new_text in a file. old_text must appear"
    " exactly once: include enough surrounding lines to make it unique.",
    "list_directory": "List a directory's entries, with / after a directory and the"
    " size of each file.",
    "search_files": "Search file contents with a regular expression; returns"
    " path:line:text for each matching line.",
    "find_files": "Find files whose path matches a glob pattern (such as **/*.py).",
}
_GUTTER = re.compile(r"^ *\d+\t", re.MULTILINE)  # read_file's line numbers


def _file_tool_specs() -> list[ToolSpec]:
    """The file tools' specs, their argument schemas taken from Harness's tools.

    `edit_file` keeps one `old_text`/`new_text` pair: Harness's direct call,
    which `call` uses, takes no `replacements` batch.
    """
    toolset = FileSystem(tools=FILE_TOOLS).get_toolset()
    assert isinstance(toolset, FileSystemToolset)
    specs = []
    for name in FILE_TOOLS:
        schema = toolset.tools[name].tool_def.parameters_json_schema
        if name == "edit_file":
            properties = {
                key: value
                for key, value in schema["properties"].items()
                if key != "replacements"
            }
            for key in ("old_text", "new_text"):
                description = properties[key].get("description")
                properties[key] = {"type": "string"} | (
                    {"description": description} if description else {}
                )
            schema = {
                "type": "object",
                "properties": properties,
                "required": ["path", "old_text", "new_text"],
                "additionalProperties": False,
            }
        specs.append(
            ToolSpec(
                name=name,
                description=_DESCRIPTIONS[name],
                input_schema=schema,
                risk="write" if name in _WRITES else "read",
            )
        )
    return specs


FILE_TOOL_SPECS = _file_tool_specs()


def file_tool_specs() -> list[ToolSpec]:
    """The file tools `HarnessFileSystem` runs, by Harness `FileSystem`'s names."""
    return [spec.model_copy(deep=True) for spec in FILE_TOOL_SPECS]


class HarnessFileSystem(FileTools):
    """The workspace's file tools (read, write, edit, list, grep, glob) on `root`,
    refusing what the path patterns refuse. `read_only_patterns` None: Harness's
    (`.git`, `.env` files, keys and secrets are readable, never written).

    The tools see the folder at `/workspace`. `in_sandbox` runs them on the
    workspace's copy in a run sandbox instead of a folder on this machine.
    """

    def __init__(
        self,
        root: Path,
        *,
        allowed_patterns: Sequence[str] = (),
        denied_patterns: Sequence[str] = (),
        read_only_patterns: Sequence[str] | None = None,
    ):
        self._backend: _Files = _LocalFiles(Path(root))
        self._toolset = _toolset(allowed_patterns, denied_patterns, read_only_patterns)

    @classmethod
    def in_sandbox(
        cls,
        box: Sandbox,
        files: Collection[str],
        *,
        allowed_patterns: Sequence[str] = (),
        denied_patterns: Sequence[str] = (),
        read_only_patterns: Sequence[str] | None = None,
    ) -> HarnessFileSystem:
        """The file tools on the copy under `/workspace` in `box`. A sandbox lists
        nothing, so `files` names the copy's files (relative paths): listings and
        searches walk them, and a write adds its file."""
        tools = cls.__new__(cls)
        tools._backend = _SandboxFiles(box, files)
        tools._toolset = _toolset(allowed_patterns, denied_patterns, read_only_patterns)
        return tools

    def tools(self) -> list[ToolSpec]:
        return file_tool_specs()

    async def call(self, tool: str, args: Mapping[str, JsonValue]) -> JsonValue:
        """A file tool's result; a refused path raises ToolFailure."""
        if tool not in FILE_TOOLS:
            raise ToolFailure("invalid_args", f"{tool!r} is not a file tool")
        try:
            result = await getattr(self._toolset, tool)(**args, workspace=self._backend)
        except Exception as error:
            kind = tool_refusal(error)
            if kind is None:
                raise
            raise ToolFailure(kind, str(error)) from error
        if tool == "read_file":  # the lines as they are, so the model can quote them
            return _GUTTER.sub("", _text(result))
        return _text(result)


def _toolset(
    allowed: Sequence[str], denied: Sequence[str], read_only: Sequence[str] | None
) -> FileSystemToolset:
    if read_only is None:  # Harness's own read-only patterns
        files = FileSystem(
            allowed_patterns=list(allowed),
            denied_patterns=list(denied),
            tools=FILE_TOOLS,
        )
    else:
        files = FileSystem(
            allowed_patterns=list(allowed),
            denied_patterns=list(denied),
            read_only_patterns=list(read_only),
            tools=FILE_TOOLS,
        )
    toolset = files.get_toolset()
    assert isinstance(toolset, FileSystemToolset)
    return toolset


def _text(result: object) -> str:
    """A tool's result as text: a file Harness returns as media is described."""
    if isinstance(result, str):
        return result
    parts = []
    for part in result if isinstance(result, list) else [result]:
        if isinstance(part, str):
            parts.append(part)
        else:
            kind = getattr(part, "media_type", "binary")
            size = len(getattr(part, "data", b""))
            parts.append(f"[{kind} file, {size} bytes: not shown as text]")
    return "\n".join(parts)


class _Files:
    """A filesystem-only workspace backend showing its files at `/workspace`:
    Pydantic AI's `SupportsFilesystem`, by its method names. It has no `run`, so
    Harness walks the files itself instead of running `rg` or `find`."""

    ref = None  # never attached by ref: it reaches its files directly

    async def working_dir(self) -> str:
        return COPY_ROOT

    @staticmethod
    def _relative(path: str) -> str:
        """`path` relative to `/workspace` ("" for the root); FileNotFoundError
        when it isn't below it."""
        path = posixpath.normpath(path)
        if path == COPY_ROOT:
            return ""
        if not path.startswith(COPY_ROOT + "/"):
            raise FileNotFoundError(path)
        return path[len(COPY_ROOT) + 1 :]

    @staticmethod
    def _entry(path: str, *, is_dir: bool, size: int | None) -> object:
        name = posixpath.basename(path) or path
        return file_entry(name, path, is_dir=is_dir, size=size)


class _LocalFiles(_Files):
    """A folder on this machine, shown at `/workspace`."""

    def __init__(self, folder: Path):
        self.folder = folder.resolve()

    def _local(self, path: str) -> Path:
        return self.folder / self._relative(path)

    async def read_bytes(self, path: str) -> bytes:
        local = self._local(path)
        if local.is_dir():
            raise IsADirectoryError(path)
        return local.read_bytes()

    async def write_bytes(self, path: str, data: bytes) -> None:
        local = self._local(path)
        local.parent.mkdir(parents=True, exist_ok=True)
        local.write_bytes(data)

    async def stat(self, path: str) -> object:
        local = self._local(path)
        is_dir = local.is_dir()
        size = None if is_dir else local.stat().st_size
        return self._entry(posixpath.normpath(path), is_dir=is_dir, size=size)

    async def list_dir(self, path: str) -> list[object]:
        local, base = self._local(path), posixpath.normpath(path)
        entries = []
        for child in sorted(local.iterdir(), key=lambda p: p.name):
            is_dir = child.is_dir()
            try:
                size = None if is_dir else child.stat().st_size
            except OSError:  # a broken link: listed, without a size
                size = None
            entries.append(
                self._entry(posixpath.join(base, child.name), is_dir=is_dir, size=size)
            )
        return entries

    async def make_dir(self, path: str) -> None:
        self._local(path).mkdir(parents=True, exist_ok=True)

    async def remove(self, path: str) -> None:
        local = self._local(path)
        if local == self.folder:
            raise ValueError("can't remove the folder itself")
        if local.is_dir() and not local.is_symlink():
            shutil.rmtree(local)
        else:
            local.unlink()

    async def exists(self, path: str) -> bool:
        try:
            return self._local(path).exists()
        except FileNotFoundError:
            return False

    async def realpath(self, path: str) -> str:
        """Where `path` leads through symlinks, as a `/workspace` path; a link out
        of the folder leads to a path outside it, which the tools refuse."""
        try:
            local = self._local(path)
        except FileNotFoundError:
            return posixpath.normpath(path)
        real = Path(os.path.realpath(local))
        if not real.is_relative_to(self.folder):
            return "/" + "outside-the-folder" + real.as_posix()
        relative = real.relative_to(self.folder).as_posix()
        return COPY_ROOT if relative == "." else f"{COPY_ROOT}/{relative}"


class _SandboxFiles(_Files):
    """The workspace's copy under `/workspace` in a run sandbox. A sandbox lists
    nothing, so the copy's files are named up front; directories are the folders
    above them, and a file's size is read when asked."""

    def __init__(self, box: Sandbox, files: Collection[str]):
        self.box, self.files = box, set(files)

    def _is_dir(self, relative: str) -> bool:
        prefix = relative + "/" if relative else ""
        return any(name.startswith(prefix) for name in self.files) or not relative

    async def read_bytes(self, path: str) -> bytes:
        relative = self._relative(path)
        if relative not in self.files and self._is_dir(relative):
            raise IsADirectoryError(path)
        return await self.box.read(posixpath.normpath(path))

    async def write_bytes(self, path: str, data: bytes) -> None:
        relative = self._relative(path)
        await self.box.write(posixpath.normpath(path), data)
        self.files.add(relative)

    async def stat(self, path: str) -> object:
        relative = self._relative(path)
        if relative not in self.files and self._is_dir(relative):
            return self._entry(posixpath.normpath(path), is_dir=True, size=None)
        data = await self.box.read(posixpath.normpath(path))
        return self._entry(posixpath.normpath(path), is_dir=False, size=len(data))

    async def list_dir(self, path: str) -> list[object]:
        relative, base = self._relative(path), posixpath.normpath(path)
        if not self._is_dir(relative):
            if relative in self.files:
                raise NotADirectoryError(path)
            raise FileNotFoundError(path)
        prefix = relative + "/" if relative else ""
        children: dict[str, bool] = {}
        for name in self.files:
            if name.startswith(prefix):
                head, _, rest = name[len(prefix) :].partition("/")
                children[head] = children.get(head, False) or bool(rest)
        return [
            self._entry(posixpath.join(base, child), is_dir=is_dir, size=None)
            for child, is_dir in sorted(children.items())
        ]

    async def make_dir(self, path: str) -> None:
        raise PermissionError("the workspace copy has no empty directories")

    async def remove(self, path: str) -> None:
        raise PermissionError("the file tools remove nothing from the workspace copy")

    async def exists(self, path: str) -> bool:
        try:
            await self.stat(path)
        except FileNotFoundError, NotADirectoryError:
            return False
        return True


# ---- Compaction (F4, #162): ClearToolResults, DeduplicateFileReads, ClampOversizedMessages
#
# Each trim is Harness's own capability, run on Pydantic AI messages that
# `ports/model.py` converts from our `Msg`, outside any agent loop (ADR 0107).
# They read nothing from Pydantic AI's RunContext but its tracer, so `_UNTRACED`
# stands in for it, and they await nothing, so `_ran` drives them to their
# result without an event loop: the model view stays a plain function.

KEEP_PAIRS = 3  # ClearToolResults' own default: the newest three results stay
CLAMP_PART_CHARS = (
    20_000  # a part over it keeps Harness's 2,000-character head and tail
)


class _Span:
    def is_recording(self) -> bool:
        return False


class _Tracer:
    @contextmanager
    def start_as_current_span(self, name: str, *args: object, **kwargs: object):
        yield _Span()


class _Untraced:
    """What a trim reads of Pydantic AI's RunContext: a tracer that records nothing."""

    tracer = _Tracer()


_UNTRACED: Any = _Untraced()


def _ran[T](step: Coroutine[Any, Any, T]) -> T:
    """The result of a coroutine that never waits on anything."""
    try:
        step.send(None)
    except StopIteration as done:
        return done.value
    step.close()
    raise RuntimeError("a Harness trim waited on I/O; a model view must be pure")


def _file_key(call: Any) -> str | None:
    """A file read's identity for DeduplicateFileReads: `read_file`'s path, and
    its page when it names one, so reading another page supersedes nothing."""
    if call.tool_name != "read_file":
        return None
    args = call.args_as_dict()
    path = args.get("path")
    if not isinstance(path, str):
        return None
    page = {k: args[k] for k in ("offset", "limit") if args.get(k) is not None}
    return json.dumps([path, page], sort_keys=True) if page else path


def _history_trim(capability: Any) -> Callable[[list[Any]], list[Any]]:
    """A Harness `compact_history` capability as a step on Pydantic AI messages."""

    def step(messages: list[Any]) -> list[Any]:
        result = _ran(capability.compact_history(_UNTRACED, trim_request(messages)))
        return messages if result is None else list(result.messages)

    return step


def _clamp(messages: list[Any]) -> list[Any]:
    """Harness ClampOversizedMessages on model text and tool-call arguments, and
    its same head-and-tail cut on tool results' text, which Harness 0.82 leaves
    to ToolOutputLimits: a view must fit the window whether or not `outputs:` is
    on. A user's own prompt is never cut."""
    clamp = ClampOversizedMessages(max_part_chars=CLAMP_PART_CHARS)
    clamped = []
    for message in _ran(clamp.compact(messages, _UNTRACED)):
        parts = [
            _clamped_result(clamp, p) if p.part_kind == "tool-return" else p
            for p in message.parts
        ]
        if any(new is not old for new, old in zip(parts, message.parts, strict=True)):
            message = dataclasses.replace(message, parts=parts)
        clamped.append(message)
    return clamped


def _clamped_result(clamp: ClampOversizedMessages, part: Any) -> Any:
    content = part.content
    if isinstance(content, str):
        cut = clamp._clamp(content)
        return part if cut is None else dataclasses.replace(part, content=cut)
    if isinstance(content, list):
        items = [
            (clamp._clamp(item) or item) if isinstance(item, str) else item
            for item in content
        ]
        if any(new is not old for new, old in zip(items, content, strict=True)):
            return dataclasses.replace(part, content=items)
    return part


TRIMS: dict[str, Callable[[list[Any]], list[Any]]] = {
    "clear_tool_results": _history_trim(ClearToolResults(keep_pairs=KEEP_PAIRS)),
    "deduplicate_file_reads": _history_trim(DeduplicateFileReads(file_key=_file_key)),
    "clamp_oversized_messages": _clamp,
}


def harness_trims(trims: Sequence[str]) -> Callable[[list[Msg]], list[Msg]]:
    """The pure model-view step for the named trims, in the order given."""
    unknown = [name for name in trims if name not in TRIMS]
    if unknown:
        raise ValueError(f"unknown compaction trims: {unknown}; known: {list(TRIMS)}")
    steps = [TRIMS[name] for name in trims]

    def trim(messages: list[Msg]) -> list[Msg]:
        if not steps:
            return list(messages)
        native = to_pydantic_ai(messages)
        for step in steps:
            native = without_notes(step(native))
        return from_pydantic_ai(native)

    return trim


# ---- Large outputs (F5, #163): ToolOutputLimits


def harness_limits(
    *, limit_chars: int, head_chars: int, tail_chars: int
) -> Callable[[str], tuple[str, str] | None]:
    """An output's head and tail when it is over `limit_chars`; None under it.

    Harness measures the output and picks its band: one `Spill` band just over
    the limit, as `ToolOutputLimits` picks one, with `RunFiles` in place of its
    `OverflowStore` (ADR 0073). The head and the tail are the agent file's
    sizes: Harness's `Truncate` counts its own "rerun the tool" marker inside
    the budget and its spill preview halves it, and neither fits a saved file
    the model reads back (ADR 0097).
    """
    if limit_chars < 1 or head_chars < 0 or tail_chars < 0:
        raise ValueError("outputs: limit_chars must be >= 1, head and tail >= 0")
    if head_chars + tail_chars >= limit_chars:
        raise ValueError("outputs: head_chars + tail_chars must be under limit_chars")
    bands = [
        Band(over=limit_chars + 1, action=Spill(preview_chars=head_chars + tail_chars))
    ]

    def cut(text: str) -> tuple[str, str] | None:
        size = measure(text, over_tokens=False, tokenizer=None)
        if not isinstance(_select_action(bands, size), Spill):
            return None
        return text[:head_chars], text[len(text) - tail_chars :]

    return cut


# ---- Memory (F3, #164): SqliteMemoryStore and PostgresMemoryStore

# A key Harness's store paths can hold, from `_digest`.
_MEMORY_KEY = re.compile(r"[0-9a-f]{32}")


class HarnessMemory(MemoryProvider):
    """The built-in provider on the stores' database: a SQLite path or a
    postgresql:// URL. Its reads are pinned per run (ADR 0142).

    Harness's store keeps files by path, so each scope is one folder, named by
    the scope's hash (a scope's characters aren't all valid in a path), and each
    memory a file in it, named by the hash of its scope and idempotency key: the
    same remember step names the same file. Every write and delete carries a
    `MemoryOperation` with that key, so a step that runs again after a kill gets
    its receipt back and writes nothing (invariant 6). The tables are made by
    the stores' migrations (ADR 0102) before the library opens them.
    """

    pinned = True

    def __init__(self, database: Path | str):
        if isinstance(database, str) and database.startswith("postgresql://"):
            from ports.postgres import AsyncPool, migrated

            migrated(database)
            pool = AsyncPool(database)
            self.store: SqliteMemoryStore | PostgresMemoryStore = PostgresMemoryStore(
                pool
            )
            self._files: Callable[[str], Awaitable[list[tuple[str, str]]]] = partial(
                pool.memories, limit=PIN_LIMIT
            )
            self._tag: Callable[[str, str | None, str], Awaitable[None]] = pool.tag
            self._own_scope: Callable[[str, str], Awaitable[None]] = (
                pool.own_memory_scope
            )
            return
        path = Path(database)
        with closing(connect(path)) as db:
            migrate(db, sqlite_migrations())
        self.store = SqliteMemoryStore(database=path)

        async def files(prefix: str) -> list[tuple[str, str]]:
            return await asyncio.to_thread(_sqlite_files, path, prefix)

        async def tag(tenant: str, file: str | None, operation: str) -> None:
            await asyncio.to_thread(_sqlite_tag, path, tenant, file, operation)

        async def own_scope(tenant: str, prefix: str) -> None:
            await asyncio.to_thread(_sqlite_own_memory_scope, path, tenant, prefix)

        self._files, self._tag, self._own_scope = files, tag, own_scope

    async def recall(
        self, scope: str, query: str, *, limit: int = 5
    ) -> list[MemoryHit]:
        """The scope's memories ranked by `ranked`, the ranking a pinned recall
        uses on the pin; an empty query lists them. The scope is read in one
        query of its latest PIN_LIMIT writes, so a snapshot is one consistent
        read."""
        folder = _folder(scope)
        files = await self._files(folder)
        memories = {path.removeprefix(folder): text for path, text in files}
        return ranked(memories, query, limit=limit)

    async def remember(self, scope: str, text: str, *, idempotency_key: str) -> str:
        if not 0 < len(text) <= MAX_TEXT:
            raise ValueError(f"A memory is 1 to {MAX_TEXT:,} characters")
        key = _digest(scope, idempotency_key)
        operation = MemoryOperation(
            id=f"remember:{key}", fingerprint=_digest(scope, text)
        )
        folder = _folder(scope)
        tenant = scope_tenant(scope)
        if tenant is not None:
            # The library commits the file before the separate tenant tag write.
            # Record its scope first so erasure can still find a half-tagged file.
            await self._own_scope(tenant, folder)
        path = folder + key
        await self.store.write(path, text, expected_version=None, operation=operation)
        await self._tagged(scope, path, operation)
        return key

    async def forget(self, scope: str, key: str, *, idempotency_key: str) -> None:
        if not _MEMORY_KEY.fullmatch(key):
            return  # never a key of ours: nothing in this scope to delete
        path = _folder(scope) + key
        operation = MemoryOperation(
            id=f"forget:{_digest(scope, idempotency_key)}",
            fingerprint=_digest(scope, key),
        )
        for _ in range(3):  # a racing delete changes the version: read it again
            found = await self.store.read(path, max_chars=1)
            version = None if found is None else found.version
            try:
                await self.store.delete(
                    path, expected_version=version, operation=operation
                )
                await self._tagged(scope, None, operation)
                return
            except MemoryConflictError:
                continue
        raise MemoryConflictError(f"memory {key!r} kept changing while forgotten")

    async def _tagged(
        self, scope: str, path: str | None, operation: MemoryOperation
    ) -> None:
        """Tag what the library just wrote with the scope's tenant (U63: every
        row a run writes carries its tenant). Its own statements can't, so this
        is a second transaction; a step run again tags again, to the same."""
        tenant = scope_tenant(scope)
        if tenant is not None:
            await self._tag(tenant, path, operation.id)


def _sqlite_own_memory_scope(database: Path, tenant: str, prefix: str) -> None:
    with closing(connect(database)) as db:
        db.execute(
            "INSERT INTO memory_scope_owners (prefix, tenant_id) VALUES (?, ?)"
            " ON CONFLICT DO NOTHING",
            (prefix, tenant),
        )


def _sqlite_tag(database: Path, tenant: str, path: str | None, operation: str) -> None:
    with closing(connect(database)) as db:
        if path is not None:
            db.execute(
                "UPDATE memory_files SET tenant_id = ? WHERE path = ?", (tenant, path)
            )
        db.execute(
            "UPDATE memory_operations SET tenant_id = ? WHERE id = ?",
            (tenant, operation),
        )


def _sqlite_files(database: Path, prefix: str) -> list[tuple[str, str]]:
    """The memory files below `prefix`, in one query on the library's table,
    which the stores' migrations made (ADR 0102)."""
    with closing(connect(database)) as db:
        return db.execute(
            "SELECT path, content FROM memory_files WHERE path >= ? AND path < ?"
            " ORDER BY version DESC, path LIMIT ?",
            (prefix, prefix + "\x7f", PIN_LIMIT),
        ).fetchall()


def _folder(scope: str) -> str:
    return hashlib.sha256(scope.encode()).hexdigest() + "/"


def _digest(*parts: str) -> str:
    encoded = json.dumps(list(parts), ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(encoded.encode()).hexdigest()[:32]


# ---- Guardrails (F6, #165): guardrails.detectors and PromptInjectionDefender

# Australian numbers beside Harness's personal-data shapes. A mobile: 04 or
# +61 4, then eight digits, spaced as people write them. A tax file number: nine
# digits (eight for an old one) in groups of three, kept only when its check
# digit holds, as `credit_card` keeps only a Luhn match.
# Match a full Git SHA before trying the numeric alternatives. Their validators
# discard the SHA match so digits inside it cannot be taken for a TFN or mobile.
# Secret and other personal-data patterns still scan the original text.
_GIT_SHA = r"\b[0-9a-fA-F]{40}\b"
AU_PATTERNS: Mapping[str, str] = {
    "au_mobile": _GIT_SHA
    + r"|(?<![\d+])(?:\+61[ -]?|0)4\d{2}[ -]?\d{3}[ -]?\d{3}(?!\d)",
    "au_tfn": _GIT_SHA + r"|(?<!\d)\d{3}[ -]?\d{3}[ -]?\d{2,3}(?!\d)",
}
_TFN_WEIGHTS = {9: (1, 4, 3, 7, 5, 8, 6, 9, 10), 8: (10, 7, 8, 4, 6, 3, 5, 1)}
NOT_SCANNED = "[redacted: text not scanned]"


def _mobile(candidate: str) -> bool:
    return len(candidate) < 40  # only the SHA alternative can be this long


def _tfn(candidate: str) -> bool:
    if len(candidate) == 40:
        return False
    digits = [int(c) for c in candidate if c.isdigit()]
    weights = _TFN_WEIGHTS.get(len(digits))
    if weights is None:
        return False
    return sum(d * w for d, w in zip(digits, weights, strict=True)) % 11 == 0


class HarnessRedactor:
    """Harness's secret and personal-data detectors plus Australian patterns,
    as one pass: overlapping matches become one placeholder (`[redacted:<name>]`),
    named for the earliest, secrets first on a tie. Text Harness won't scan
    (NFKC would lengthen it too far) is replaced whole."""

    def __init__(self, *, secrets_only: bool = False):
        # Harness's detector over the three pattern sets; `secret_data()` and
        # `personal_data()` build the same detector over one set each, but take
        # no validator for an extra pattern, which the TFN check needs.
        au = (
            ("au_mobile", re.compile(AU_PATTERNS["au_mobile"]), _mobile),
            ("au_tfn", re.compile(AU_PATTERNS["au_tfn"]), _tfn),
        )
        compiled = _compile(DEFAULT_SECRET_PATTERNS, None, None)
        if not secrets_only:
            compiled = (*compiled, *_compile(DEFAULT_PII_PATTERNS, None, None), *au)
        self._detect = _redactor(compiled, "[redacted:{name}]", MAX_ADDED_CHARS)

    def redact(self, text: str) -> str:
        verdict = self._detect(text)
        if verdict.action == "allow":
            return text
        if verdict.action == "replace" and isinstance(verdict.replacement, str):
            return verdict.replacement
        return NOT_SCANNED  # blocked: fail closed


class HarnessInjectionCheck:
    """Harness PromptInjectionDefender's detection, without its capability: the
    defender's pattern tier (no ML model) on the text as a bare-string tool
    result, flagged as the defender reports a verdict to `on_detection`."""

    def __init__(self):
        with extra_imports("blocks"):
            from pydantic_ai_harness.prompt_injection_defender import (
                PromptInjectionDefender,
            )
            from pydantic_ai_harness.prompt_injection_defender._capability import (
                _flagged,
            )

        self._defense = PromptInjectionDefender()._defense
        self._flagged = _flagged

    def check(self, text: str) -> str | None:
        verdict = self._defense.defend_tool_result({"content": text}, "tool")
        if not self._flagged(verdict):
            return None
        found = ", ".join(verdict.detections) or "no named pattern"
        return f"possible prompt injection (risk {verdict.risk_level}: {found})"


# ---- Spend limits (F8, #223): spend_limits' PostgresSpendStore and InMemorySpendStore


def harness_spend_store(
    database: str | None = None, *, pool: Pool | None = None
) -> SpendStore:
    """Harness's spend store behind our `SpendStore` (ADR 0113, ADR 0117): its
    `InMemorySpendStore` for None (unit tests), its `PostgresSpendStore` on the
    schema a `postgresql://` URL names, on `pool` when given (#110)."""
    # Upstream defaults to an hour; a killed run can resume much later.
    retain = timedelta(days=365_000)
    upstream: BatchSpendStore = (
        InMemorySpendStore(dedup_retain=retain)
        if database is None
        else PostgresSpendStore(SpendPool(database, pool=pool), dedup_retain=retain)
    )
    return _SpendStore(upstream)


class _SpendStore(SpendStore):
    def __init__(self, store: BatchSpendStore):
        self.store = store

    @staticmethod
    def _totals(totals: Mapping[str, HarnessSpent]) -> dict[str, Spent]:
        return {
            key: Spent(
                usd=value.usd,
                tokens=value.tokens,
                requests=value.requests,
                unpriced_requests=value.unpriced_requests,
            )
            for key, value in totals.items()
        }

    async def get_many(self, keys: Sequence[str]) -> Mapping[str, Spent]:
        return self._totals(await self.store.get_many(keys))

    async def add_many(self, entries: Sequence[SpendEntry]) -> Mapping[str, Spent]:
        return self._totals(
            await self.store.add_many(
                [
                    HarnessSpendEntry(
                        key=entry.key,
                        usd=entry.usd,
                        tokens=entry.tokens,
                        requests=entry.requests,
                        unpriced=entry.unpriced,
                        token=entry.token,
                        ttl=None
                        if entry.ttl_s is None
                        else timedelta(seconds=entry.ttl_s),
                    )
                    for entry in entries
                ]
            )
        )


# ---- Cache-bust warnings (P8, #222): warn_on_cache_busts' detection


class CacheCall(BaseModel):
    """One model call's cache usage, as `cache_bust_check` reads it."""

    at: float  # seconds, any epoch, increasing
    usage: Usage  # cache_read and cache_write tokens
    provider: str
    model: str
    compacted: bool = False  # compaction rewrote the history before this call


class CacheVerdict(BaseModel):
    """A collapse: the call read back less than the prefix its provider and model
    had established, by more than 5% of it and at least 2,000 tokens."""

    reason: Literal["unexpected", "unknown", "ttl_expired", "compacted", "unreported"]
    warn: bool  # unexpected or unknown, and the first since the cache last held
    missed_tokens: int


def cache_bust_check(
    calls: Sequence[CacheCall], *, retention_s: float | None
) -> list[CacheVerdict | None]:
    """Harness `WarnOnCacheBusts`'s detection over a run's calls, in order: a
    verdict per call, None where nothing collapsed. Marks are kept per (provider,
    model); after a collapse the mark re-baselines to what that call established,
    so a moved prefix warns once until a healthy read-back. `retention_s` is the
    provider's cache retention (None: unpublished, so a collapse is "unknown")."""
    marks: dict[tuple[str, str], _CacheMark] = {}
    return [_check_cache(marks, call, retention_s) for call in calls]


# Adapted from pydantic-ai 2.82.0's _cache_health.py (MIT), the detector used by
# pydantic-ai-harness 0.82.0 WarnOnCacheBusts. Calls supply time explicitly so H5
# and live observers can use the same state transition.
@dataclass(frozen=True)
class _CacheMark:
    at: float
    established: int
    alerted: bool


def _check_cache(
    marks: dict[tuple[str, str], _CacheMark],
    call: CacheCall,
    retention_s: float | None,
) -> CacheVerdict | None:
    key = (call.provider, call.model)
    previous = marks.get(key, _CacheMark(call.at, 0, False))
    read, write = call.usage.cache_read, call.usage.cache_write
    established = previous.established
    missed = established - read
    if missed < MIN_MISSED_TOKENS or missed <= established * MIN_MISSED_RATIO:
        if read or write:
            marks[key] = _CacheMark(call.at, max(established, read + write), False)
        return None

    if not read and not write:
        return CacheVerdict(reason="unreported", warn=False, missed_tokens=missed)
    if call.compacted:
        reason = "compacted"
    elif retention_s is None:
        reason = "unknown"
    elif call.at - previous.at > retention_s:
        reason = "ttl_expired"
    else:
        reason = "unexpected"
    warn = reason in ("unexpected", "unknown") and not previous.alerted
    marks[key] = _CacheMark(call.at, read + write, previous.alerted or warn)
    return CacheVerdict(reason=reason, warn=warn, missed_tokens=missed)


class CacheObserver(Observer):
    """Process-local marks, isolated by run, agent effect path, provider and model."""

    def __init__(self):
        self.runs: OrderedDict[str, dict[tuple[str, ...], _CacheHistory]] = (
            OrderedDict()
        )

    @contextmanager
    def effect_scope(self, ctx: EffectContext, effect: Effect) -> Generator[None]:
        if not isinstance(effect, CallLLM):
            yield
            return

        def observe(
            provider: str,
            model: str,
            usage: Usage,
            retention_s: float | None,
            compaction: str | None,
            model_span: object | None,
        ) -> None:
            if not (usage.cache_read or usage.cache_write):
                return
            agents = self.runs.setdefault(ctx.run_id, {})
            self.runs.move_to_end(ctx.run_id)
            if len(self.runs) > 4096:
                self.runs.popitem(last=False)
            history = agents.setdefault(ctx.path[:-1], _CacheHistory())
            key = (provider, model)
            call = CacheCall(
                at=time.monotonic(),
                usage=usage,
                provider=provider,
                model=model,
                compacted=compaction is not None
                and history.compactions.get(key) != compaction,
            )
            history.compactions[key] = compaction
            verdict = _check_cache(history.marks, call, retention_s)
            if verdict is not None and verdict.warn:
                # Keep OpenTelemetry in its adapter. The provider span is
                # still current while the model port calls this observer.

                logging.getLogger(__name__).warning(
                    "Prompt cache hit collapsed for %s/%s (%s, %d missed tokens)",
                    provider,
                    model,
                    verdict.reason,
                    verdict.missed_tokens,
                )
                with suppress(MissingExtra):
                    from ports.otel import cache_bust_event

                    cache_bust_event(
                        model_span,
                        provider,
                        model,
                        verdict.reason,
                        verdict.missed_tokens,
                    )

        token = CACHE_USAGE.set(observe)
        try:
            yield
        finally:
            CACHE_USAGE.reset(token)

    def run_started(self, run: RunInfo) -> None:
        pass

    def effect_started(self, ctx: EffectContext, effect: Effect) -> None:
        pass

    def effect_finished(
        self, ctx: EffectContext, effect: Effect, result: EffectResult, usage: Usage
    ) -> None:
        pass

    def human_requested(
        self, ctx: EffectContext, request: ApprovalRequest | Question
    ) -> None:
        pass

    def human_resolved(
        self,
        ctx: EffectContext,
        request: ApprovalRequest | Question,
        decision: Decision | Choice,
    ) -> None:
        pass

    def run_finished(self, run: RunInfo, outcome: RunStatus) -> None:
        if isinstance(outcome, Finished):
            self.runs.pop(run.run_id, None)

    def run_raised(self, run: RunInfo, error_type: str, message: str) -> None:
        self.runs.pop(run.run_id, None)


class _CacheHistory:
    def __init__(self):
        self.marks: dict[tuple[str, str], _CacheMark] = {}
        self.compactions: dict[tuple[str, str], str | None] = {}
