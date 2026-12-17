"""Run files (F5, ADR 0073): a tool's full output, saved with its run when it is
over the agent's limit, keyed by thread, run and effect path."""

from typing import Protocol

from pydantic import BaseModel

from kernel.ids import RunScope


class RunFile(BaseModel):
    path: str
    size: int


class RunFiles(Protocol):
    def put(self, scope: RunScope, data: bytes) -> RunFile:
        """Idempotent per scope; the path names the effect path."""
        raise NotImplementedError

    def read(
        self,
        thread_id: str,
        run_id: str,
        path: str,
        *,
        offset: int = 0,
        limit: int | None = None,
    ) -> bytes:
        raise NotImplementedError
