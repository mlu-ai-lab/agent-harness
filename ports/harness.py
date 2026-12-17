"""Every pydantic-ai-harness adapter (ADR 0069): the one module that imports
`pydantic_ai_harness` (invariant 1, G2), and the one that imports `e2b`, which
the E2B sandbox needs for metadata Harness's backend doesn't set. Each block
adds its section here.

Harness pieces run inside our saved steps, never inside Pydantic AI's agent loop.
When a piece needs Pydantic AI messages, `ports/model.py` converts our `Msg`
(`to_pydantic_ai`, `from_pydantic_ai`); this module never imports `pydantic_ai`.
"""

import asyncio
import shutil
from collections.abc import Callable, Mapping, Sequence
from importlib.metadata import version
from pathlib import Path

import e2b
import pydantic_ai_harness  # noqa: F401  # the pinned library each block's adapter borrows from
from pydantic import JsonValue
from pydantic_ai_harness.docker_container import (
    DockerContainer,
    DockerContainerBackend,
)
from pydantic_ai_harness.e2b_sandbox import E2BSandbox as HarnessE2B
from pydantic_ai_harness.e2b_sandbox import E2BSandboxBackend
from pydantic_ai_harness.tool_output_limits import Band, Spill
from pydantic_ai_harness.tool_output_limits._capability import _select_action
from pydantic_ai_harness.tool_output_limits._payload import measure

from contract.memory import MemoryHit, MemoryProvider
from contract.messages import Msg
from contract.sandbox import CommandResult, Sandbox, SandboxBackend, SandboxGone
from kernel.effects import ToolSpec
from ports.model import workspace, workspace_gone, workspace_ref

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
        self._harness = HarnessE2B(template=template)  # attaches and kills by ref

    async def _ids(self, name: str) -> list[str]:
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
        sandbox = await e2b.AsyncSandbox.create(
            template=self.template,
            timeout=E2B_LIFETIME_S,
            metadata={SANDBOX_LABEL: name},
            allow_internet_access=network,
        )
        backend = E2BSandboxBackend(sandbox=sandbox, allow_internet_access=network)
        return await _checked(name, backend)

    async def delete(self, name: str) -> None:
        for sandbox_id in await self._ids(name):
            await self._harness.destroy(workspace_ref("e2b", sandbox_id))


# ---- Workspace (F2, #161): Harness FileSystem with its path patterns


class HarnessFileSystem:
    """The workspace's file tools (read, write, edit, list, grep, glob) on `root`,
    refusing what the path patterns refuse. `read_only_patterns` None: Harness's."""

    def __init__(
        self,
        root: Path,
        *,
        allowed_patterns: Sequence[str] = (),
        denied_patterns: Sequence[str] = (),
        read_only_patterns: Sequence[str] | None = None,
    ):
        raise NotImplementedError("#161: HarnessFileSystem (F2)")

    def tools(self) -> list[ToolSpec]:
        raise NotImplementedError("#161: HarnessFileSystem.tools (F2)")

    async def call(self, tool: str, args: Mapping[str, JsonValue]) -> JsonValue:
        """A file tool's result; a refused path raises ToolFailure."""
        raise NotImplementedError("#161: HarnessFileSystem.call (F2)")


# ---- Compaction (F4, #162): ClearToolResults, DeduplicateFileReads, ClampOversizedMessages


def harness_trims(trims: Sequence[str]) -> Callable[[list[Msg]], list[Msg]]:
    """The pure model-view step for the named trims, in the order given."""
    raise NotImplementedError("#162: harness_trims (F4)")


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


class HarnessMemory(MemoryProvider):
    """The built-in provider on the stores' database: a SQLite path or a
    postgresql:// URL. Its reads are pinned per run."""

    pinned = True

    def __init__(self, database: Path | str):
        raise NotImplementedError("#164: HarnessMemory (F3)")

    async def recall(
        self, scope: str, query: str, *, limit: int = 5
    ) -> list[MemoryHit]:
        raise NotImplementedError("#164: HarnessMemory.recall (F3)")

    async def remember(self, scope: str, text: str, *, idempotency_key: str) -> str:
        raise NotImplementedError("#164: HarnessMemory.remember (F3)")

    async def forget(self, scope: str, key: str, *, idempotency_key: str) -> None:
        raise NotImplementedError("#164: HarnessMemory.forget (F3)")


# ---- Guardrails (F6, #165): guardrails.detectors and PromptInjectionDefender


class HarnessRedactor:
    """Harness's secret and personal-data detectors plus Australian patterns."""

    def __init__(self):
        raise NotImplementedError("#165: HarnessRedactor (F6)")

    def redact(self, text: str) -> str:
        raise NotImplementedError("#165: HarnessRedactor.redact (F6)")


class HarnessInjectionCheck:
    """Harness PromptInjectionDefender's detection, without its capability."""

    def __init__(self):
        raise NotImplementedError("#165: HarnessInjectionCheck (F6)")

    def check(self, text: str) -> str | None:
        raise NotImplementedError("#165: HarnessInjectionCheck.check (F6)")
