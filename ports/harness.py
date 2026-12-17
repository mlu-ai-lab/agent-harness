"""Every pydantic-ai-harness adapter (ADR 0069): the one module that imports
`pydantic_ai_harness` (invariant 1, G2). Each block adds its section here.

Harness pieces run inside our saved steps, never inside Pydantic AI's agent loop.
When a piece needs Pydantic AI messages, `ports/model.py` converts our `Msg`.
The stubs import nothing from the library yet: #156 pins it.
"""

from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

from pydantic import JsonValue

from contract.memory import MemoryHit, MemoryProvider
from contract.messages import Msg
from contract.sandbox import Sandbox, SandboxBackend
from kernel.effects import ToolSpec

# ---- Sandbox (F7, #160): Harness DockerContainerBackend and E2BSandboxBackend


class DockerSandbox(SandboxBackend):
    """Run sandboxes as Docker containers named by `sandbox_name`; no network
    unless `create(network=True)`. `image` None: the backend's default image."""

    def __init__(self, *, image: str | None = None):
        raise NotImplementedError("#160: DockerSandbox (F7)")

    async def attach(self, name: str) -> Sandbox:
        raise NotImplementedError("#160: DockerSandbox.attach (F7)")

    async def create(self, name: str, *, network: bool = False) -> Sandbox:
        raise NotImplementedError("#160: DockerSandbox.create (F7)")

    async def delete(self, name: str) -> None:
        raise NotImplementedError("#160: DockerSandbox.delete (F7)")


class E2BSandbox(SandboxBackend):
    """Run sandboxes on E2B; the key is E2B_API_KEY, from Doppler."""

    def __init__(self, *, template: str | None = None):
        raise NotImplementedError("#160: E2BSandbox (F7)")

    async def attach(self, name: str) -> Sandbox:
        raise NotImplementedError("#160: E2BSandbox.attach (F7)")

    async def create(self, name: str, *, network: bool = False) -> Sandbox:
        raise NotImplementedError("#160: E2BSandbox.create (F7)")

    async def delete(self, name: str) -> None:
        raise NotImplementedError("#160: E2BSandbox.delete (F7)")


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
    """An output's head and tail when it is over `limit_chars`; None under it."""
    raise NotImplementedError("#163: harness_limits (F5)")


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
