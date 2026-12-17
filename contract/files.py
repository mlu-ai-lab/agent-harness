"""Run files (F5, ADR 0073): a tool's full output, saved with its run when it is
over the agent's limit, keyed by thread, run and effect path."""

from typing import Protocol

from pydantic import BaseModel

from kernel.ids import RunScope

FOLDER = "outputs"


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
        """`limit` bytes from byte `offset` (None: to the end). Raises
        FileNotFoundError when the run has no file at `path`."""
        raise NotImplementedError


def file_path(scope: RunScope) -> str:
    """The file's path in its run: the effect path, as `outputs/tool:2.0`.

    No run id: the stores key it by thread and run, so a replay and a resume
    name the same file, and no other run can reach it.
    """
    return "/".join((FOLDER, *scope.path))


def check_window(offset: int, limit: int | None) -> None:
    if offset < 0 or (limit is not None and limit < 0):
        raise ValueError(f"offset and limit must be >= 0, not {offset}, {limit}")
