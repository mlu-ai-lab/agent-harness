"""The run sandbox's ports (F7, ADR 0070).

Each run's contained tools act in one sandbox, named from the run by
`sandbox_name`. A resume reattaches to it by name; when it is gone, the run gets a
fresh one and the `SandboxLog`'s finished commands are replayed into it in the
order they finished. The protocols live here so `features/sandbox.py` and the
backends in `ports/harness.py` can both import them (ADR 0069).
"""

from typing import Protocol

from pydantic import BaseModel, JsonValue

from kernel.ids import RunScope


class CommandResult(BaseModel):
    exit_code: int
    stdout: str
    stderr: str


class SandboxGone(Exception):
    """No sandbox has this name: deleted, lost in a reboot, or on another machine."""


class Sandbox(Protocol):
    name: str

    async def run(
        self, command: str, *, timeout_s: float | None = None
    ) -> CommandResult:
        raise NotImplementedError

    async def write(self, path: str, data: bytes) -> None:
        raise NotImplementedError

    async def read(self, path: str) -> bytes:
        raise NotImplementedError


class SandboxBackend(Protocol):
    async def attach(self, name: str) -> Sandbox:
        """The running sandbox called `name`; raises SandboxGone."""
        raise NotImplementedError

    async def create(self, name: str, *, network: bool = False) -> Sandbox:
        raise NotImplementedError

    async def delete(self, name: str) -> None:
        """No error when it is already gone."""
        raise NotImplementedError


class SandboxLog(Protocol):
    """A run's finished contained commands, in finish order."""

    def append(self, scope: RunScope, command: JsonValue) -> None:
        """Idempotent per scope."""
        raise NotImplementedError

    def commands(self, thread_id: str, run_id: str) -> list[JsonValue]:
        raise NotImplementedError


def sandbox_name(thread_id: str, run_id: str) -> str:
    """Stable for the run, and valid as a Docker container name."""
    raise NotImplementedError("#160: sandbox_name (F7)")
