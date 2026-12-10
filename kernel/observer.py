"""Observers watch runs and effects and can never change them (invariant 18).

Hosts call `Observers`, the kernel's fan-out: it hands each observer its own
deep copy of every argument, so one that mutates what it receives changes
neither the run nor what the next observer sees, and drops any exception a
callback raises. Effect callbacks fire inside the effect's durable step, after
the step counts its attempt (ADR 0009), so a replayed finished step fires
nothing and a step re-entered after a crash reports its next attempt.

Two optional protocols sit beside `Observer`, for observers that need more than
`RunInfo` and `EffectContext` carry: `RunInputs` (what a run was started with,
ADR 0044) and `AgentSpans` (each agent's place in its run's trace, ADR 0061).
"""

import copy
import logging
from collections.abc import Sequence
from typing import Annotated, Protocol, runtime_checkable

from pydantic import AfterValidator, BaseModel, Field

from kernel.context import RunContext
from kernel.effects import ApprovalRequest, Decision, Effect, EffectResult, Usage
from kernel.ids import RunScope
from kernel.ports import RunStatus
from kernel.version import VersionStamp

_log = logging.getLogger(__name__)


class EffectContext(BaseModel):
    thread_id: str
    run_id: str
    path: tuple[str, ...]
    attempt: int

    @classmethod
    def at(cls, scope: RunScope, attempt: int) -> EffectContext:
        """The context of the step at `scope` on its `attempt`-th entry."""
        return cls(
            thread_id=scope.thread_id,
            run_id=scope.run_id,
            path=scope.path,
            attempt=attempt,
        )


class RunInfo(BaseModel):
    thread_id: str
    run_id: str
    agent: str
    context: RunContext = Field(default_factory=RunContext)  # K6


def _nonzero(value: str) -> str:
    if int(value, 16) == 0:
        raise ValueError("an all-zero id is invalid")
    return value


class AgentSpan(BaseModel):
    """Where one agent's span sits in its run's trace (P4, ADR 0061).

    Runtime metadata, never brain state: the host generates `trace_id` when the
    run starts and saves it with the run; it allocates `span_id` and
    `started_at` when the agent starts, in the agent's first saved step, so
    every process that runs the agent's steps reads the same values back. An
    observer parents the agent's effects on `span_id` and emits the agent's own
    span once, when the agent finishes, with this id and start time.
    """

    trace_id: Annotated[str, Field(pattern=r"^[0-9a-f]{32}$"), AfterValidator(_nonzero)]
    span_id: Annotated[str, Field(pattern=r"^[0-9a-f]{16}$"), AfterValidator(_nonzero)]
    started_at: int  # nanoseconds since the epoch, as OpenTelemetry counts


class Observer(Protocol):
    def run_started(self, run: RunInfo) -> None:
        raise NotImplementedError

    def effect_started(self, ctx: EffectContext, effect: Effect) -> None:
        raise NotImplementedError

    def effect_finished(
        self,
        ctx: EffectContext,
        effect: Effect,
        result: EffectResult,
        usage: Usage,
    ) -> None:
        raise NotImplementedError

    def run_finished(self, run: RunInfo, outcome: RunStatus) -> None:
        raise NotImplementedError

    def human_requested(self, ctx: EffectContext, request: ApprovalRequest) -> None:
        raise NotImplementedError

    def human_resolved(
        self, ctx: EffectContext, request: ApprovalRequest, decision: Decision
    ) -> None:
        raise NotImplementedError


@runtime_checkable
class RunInputs(Protocol):
    """Optional beside `Observer`: what each run was started with (ADR 0044).

    Hosts call it right after `run_started`, on every segment, with the task and
    cost cap `Host.start` was given, so an observer that needs them (the E2
    `Recorder`) gets them however the run was started. `RunInfo` keeps the
    fields fixed in prd.md section 7.
    """

    def run_input(self, run: RunInfo, task: str, max_cost_usd: float | None) -> None:
        raise NotImplementedError


@runtime_checkable
class AgentSpans(Protocol):
    """Optional beside `Observer`: each agent's place in its run's trace (P4).

    Hosts call it right after each agent's version step, every time the agent
    runs in a process (the root on every segment, a sub-agent whenever its step
    runs), with the agent's run scope, its `AgentSpan` and the stamp it runs
    on. A tracer needs these to parent spans across pauses, kills and workers;
    `RunInfo` and `EffectContext` keep the fields fixed in prd.md section 7.
    """

    def agent_span(self, scope: RunScope, span: AgentSpan, stamp: VersionStamp) -> None:
        raise NotImplementedError


class Observers(Observer, RunInputs, AgentSpans):
    """Every observer behind one call: copies in, nothing out, errors dropped."""

    def __init__(self, observers: Sequence[Observer] = ()):
        self.observers = tuple(observers)

    def _each(self, callback: str, *args: object) -> None:
        for observer in self.observers:
            _call(observer, callback, args)

    def run_started(self, run: RunInfo) -> None:
        self._each("run_started", run)

    def run_input(self, run: RunInfo, task: str, max_cost_usd: float | None) -> None:
        for observer in self.observers:
            if isinstance(observer, RunInputs):
                _call(observer, "run_input", (run, task, max_cost_usd))

    def agent_span(self, scope: RunScope, span: AgentSpan, stamp: VersionStamp) -> None:
        for observer in self.observers:
            if isinstance(observer, AgentSpans):
                _call(observer, "agent_span", (scope, span, stamp))

    def effect_started(self, ctx: EffectContext, effect: Effect) -> None:
        self._each("effect_started", ctx, effect)

    def effect_finished(
        self,
        ctx: EffectContext,
        effect: Effect,
        result: EffectResult,
        usage: Usage,
    ) -> None:
        self._each("effect_finished", ctx, effect, result, usage)

    def run_finished(self, run: RunInfo, outcome: RunStatus) -> None:
        self._each("run_finished", run, outcome)

    def human_requested(self, ctx: EffectContext, request: ApprovalRequest) -> None:
        self._each("human_requested", ctx, request)

    def human_resolved(
        self, ctx: EffectContext, request: ApprovalRequest, decision: Decision
    ) -> None:
        self._each("human_resolved", ctx, request, decision)


def _call(observer: object, callback: str, args: tuple[object, ...]) -> None:
    """One callback with its own copy of `args`; an exception is logged, not raised."""
    try:
        getattr(observer, callback)(*copy.deepcopy(args))
    except Exception:
        _log.warning("observer %r failed in %s", observer, callback, exc_info=True)
