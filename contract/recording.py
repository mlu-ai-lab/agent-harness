"""Recordings (E2, ADR 0026): every model and tool result of a run, for replay.

Keyed by (thread, run, effect path, attempt) and written inside the effect's
durable step by the `Recorder` observer (ports/replay.py), so a replayed
completed step records nothing twice.
"""

from typing import Literal, Protocol

from pydantic import BaseModel, JsonValue


class Recording(BaseModel):
    thread_id: str
    run_id: str
    path: tuple[str, ...]
    attempt: int
    kind: Literal["model", "tool"]
    request_hash: str  # model: messages, tools, settings; tool: name and arguments
    result: JsonValue


class RecordingStore(Protocol):
    def put(self, recording: Recording) -> None:
        """Idempotent per (thread, run, path, attempt)."""
        raise NotImplementedError

    def run(self, run_id: str) -> list[Recording]:
        raise NotImplementedError
