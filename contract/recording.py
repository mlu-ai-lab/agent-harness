"""Recordings (E2, ADR 0026): every model and tool result of a run, for replay.

Keyed by (thread, run, effect path, attempt) and written inside the effect's
durable step by the `Recorder` observer (ports/replay.py), so a replayed
completed step records nothing twice.

A replay also needs what a run was asked and how its questions were answered,
which no model or tool result holds: `RunRecords` keeps both (ADR 0039). A store
that has them implements it too, as `SQLiteRecordingStore` does.
"""

import json
from hashlib import sha256
from typing import Literal, Protocol, runtime_checkable

from pydantic import BaseModel, JsonValue

from kernel.effects import Decision, ToolSpec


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


class RecordedRun(BaseModel):
    """What a run was started with: its root agent, task and cost cap."""

    thread_id: str
    run_id: str
    agent: str
    task: str
    max_cost_usd: float | None = None


class RecordedDecision(BaseModel):
    """The decision that settled a gated call, by the call's run scope."""

    thread_id: str
    run_id: str
    path: tuple[str, ...]  # the gated tool call's effect path (the request's scope)
    decision: Decision


@runtime_checkable
class RunRecords(Protocol):
    """Optional: each run's start and decisions, so a replay needs nothing else."""

    def begin(self, run: RecordedRun) -> None:
        """Record a run's start; the first one recorded for a run id is kept."""
        raise NotImplementedError

    def started(self, run_id: str) -> RecordedRun | None:
        raise NotImplementedError

    def decide(self, decided: RecordedDecision) -> None:
        """Record a decision; the first one recorded for a run scope is kept."""
        raise NotImplementedError

    def decisions(self, run_id: str) -> list[RecordedDecision]:
        raise NotImplementedError


def model_request_hash(
    messages: list[JsonValue], tools: list[ToolSpec], settings: dict[str, JsonValue]
) -> str:
    """The request hash of a model call: what the model was sent (ADR 0039)."""
    return _hash(
        [
            "model",
            messages,
            [tool.model_dump(mode="json") for tool in tools],
            settings,
        ]
    )


def tool_request_hash(name: str, args: dict[str, JsonValue]) -> str:
    """The request hash of a tool call: its name and arguments (ADR 0039)."""
    return _hash(["tool", name, args])


def _hash(payload: JsonValue) -> str:
    """sha256 hex of compact, key-sorted UTF-8 JSON: the same bytes in every process.

    Recordings are stored with these hashes: never change the encoding.
    """
    encoded = json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )
    return sha256(encoded.encode()).hexdigest()
