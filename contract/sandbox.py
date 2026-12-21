"""The run sandbox's ports (F7, ADR 0070).

Each run's contained tools act in one sandbox, named from the run by
`sandbox_name`. A resume reattaches to it by name; when it is gone, the run gets a
fresh one and the `SandboxLog`'s finished commands are replayed into it in the
order they finished. The protocols live here so `features/sandbox.py` and the
backends in `ports/harness.py` can both import them (ADR 0069).

`SandboxBackend` lists nothing, so the harness keeps its own record of the
sandboxes it created and when each expires: `SandboxIndex`, optional beside
`SandboxLog` as `LedgerIndex` is beside `LedgerStore` (ADR 0096).
"""

import json
from hashlib import sha256
from typing import Protocol, runtime_checkable

from pydantic import BaseModel, Field, JsonValue

from kernel.agent import FailClosed
from kernel.ids import RunScope


class CommandResult(BaseModel):
    exit_code: int
    stdout: str
    stderr: str


class NetworkCommandResult(CommandResult):
    """A command result with runtime-reported refusals for the audit trail."""

    refused_domains: tuple[str, ...] = Field(exclude=True)


class SandboxGone(Exception):
    """No sandbox has this name: deleted, lost in a reboot, or on another machine."""


class SandboxUnavailable(FailClosed):
    """The selected sandbox failed before it accepted the command."""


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


@runtime_checkable
class SandboxIndex(Protocol):
    """Optional: the sandboxes a harness created, by name, with the backend that
    holds each (its class name) and when it expires, for the sweep."""

    def track(
        self,
        name: str,
        backend: str,
        expires_at: float,
        *,
        thread_id: str | None = None,
    ) -> None:
        """Record `name` as building, before it is created; tracking it again
        moves its expiry and marks it building again. `thread_id`: the run's
        thread, whose owner's tenant the row carries (S3)."""
        raise NotImplementedError

    def built(self, name: str) -> None:
        """`name` is created and its log replayed: no longer building."""
        raise NotImplementedError

    def building(self, name: str) -> bool:
        """Whether `name` was tracked and never built: a kill cut its create or
        its replay short, so it can't stand for the run's sandbox."""
        raise NotImplementedError

    def touch(self, name: str, expires_at: float) -> None:
        """The run used `name`: move its expiry; no error when it isn't tracked."""
        raise NotImplementedError

    def untrack(self, name: str) -> None:
        """Forget `name`, once it is deleted; no error when it isn't tracked."""
        raise NotImplementedError

    def tracked(self, name: str) -> str | None:
        """The backend that holds `name`, or None when it isn't tracked."""
        raise NotImplementedError

    def expired(self, backend: str, now: float) -> list[str]:
        """The names on `backend` whose expiry is at or before `now`, sorted."""
        raise NotImplementedError


def sandbox_name(thread_id: str, run_id: str) -> str:
    """Stable for the run, and valid as a Docker container name.

    `harness-` and 32 hex digits of the sha256 of `[thread_id, run_id]` as compact
    JSON, the encoding idempotency keys use: lowercase, 40 characters, so it is
    also a DNS label and an E2B metadata value. Stored names depend on it.
    """
    encoded = json.dumps(
        [thread_id, run_id], separators=(",", ":"), ensure_ascii=False
    ).encode()
    return "harness-" + sha256(encoded).hexdigest()[:32]
