"""Recordings (E2, ADR 0026): every model and tool result of a run, for replay.

Keyed by (thread, run, effect path, attempt) and written inside the effect's
durable step by the `Recorder` observer (ports/replay.py), so a replayed
completed step records nothing twice.

A replay also needs what a run was asked and how each question was answered,
which no model or tool result holds: `RunRecords` keeps both (ADR 0039). A store
that has them implements it too, as `SQLiteRecordingStore` does.
"""

import json
from hashlib import sha256
from typing import Literal, Protocol, runtime_checkable

from pydantic import BaseModel, Field, JsonValue

from contract.records import EffectRecord
from contract.run_input import RunTask
from kernel.context import RunContext
from kernel.effects import AgentResult, Choice, Decision, ToolSpec
from kernel.observer import EffectContext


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
    """What a run was started with: its root agent, task, cost cap and run context,
    and the state it continued, if it continued its thread (ADR 0095).

    The context holds the credentials handle, never a secret (K6). A run recorded
    before it was kept acts for `RunContext()`, with the tighter of its cap and
    budget as `max_cost_usd` (ADR 0055), so its replay stops where it stopped.
    """

    thread_id: str
    run_id: str
    agent: str
    task: RunTask
    max_cost_usd: float | None = None  # the run's own; the context's budget is apart
    context: RunContext = RunContext()
    # The final state of the thread's last run, which the root's brain started
    # from; None for a run that started fresh, or one recorded before #184.
    previous: dict[str, JsonValue] | None = None
    trace_id: str | None = None
    finished: AgentResult | None = None
    redact: bool = False
    real_data: bool = Field(default=False, exclude=True)


class RecordedDecision(BaseModel):
    """How one ask settled: a decision, a question's choice (F9), or stale
    (ADR 0044).

    A stale ask (expired, or answered for other arguments) is asked again under
    the next approval id, so each ask of a gated call is kept apart. A stale ask
    recorded before its error was kept has `stale` None. A question's ask keeps
    its question id as `approval_id` and the question's hash as `args_hash`.
    """

    thread_id: str
    run_id: str
    path: tuple[str, ...]  # the request's scope: the gated or asking call's path
    approval_id: str  # or the question id
    args_hash: str  # original request hash (older approvals may hold the shown hash)
    decision: Decision | Choice | None  # None: the ask went stale
    stale: str | None = None  # a stale ask's error, as its brain saw it (ADR 0080)


@runtime_checkable
class RunRecords(Protocol):
    """Optional: each run's start and decisions, so a replay needs nothing else."""

    def begin(self, run: RecordedRun) -> None:
        """Record a run's start; the first one recorded for a run id is kept."""
        raise NotImplementedError

    def started(self, run_id: str) -> RecordedRun | None:
        raise NotImplementedError

    def decide(self, decided: RecordedDecision) -> None:
        """Record how an ask settled; the first per run scope and approval id is kept."""
        raise NotImplementedError

    def decisions(self, run_id: str) -> list[RecordedDecision]:
        raise NotImplementedError


@runtime_checkable
class RecordDetails(Protocol):
    """Public record data kept alongside the E2 replay inputs."""

    def put_effect(
        self, ctx: EffectContext, effect: EffectRecord, recording: Recording | None
    ) -> None: ...

    def effects(self, run_id: str) -> list[EffectRecord]: ...

    def trace(self, run_id: str, trace_id: str) -> None: ...

    def finish(self, run_id: str, result: AgentResult) -> bool:
        """Save the first finished result and report whether it was newly saved."""
        ...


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
