"""Observers watch runs and effects and can never change them (invariant 18).

Hosts call `Observers`, the kernel's fan-out: it hands each observer its own
deep copy of every argument, so one that mutates what it receives changes
neither the run nor what the next observer sees, and drops any exception a
callback raises. Effect callbacks fire inside the effect's durable step, after
the step counts its attempt (ADR 0009), so a replayed finished step fires
nothing and a step re-entered after a crash reports its next attempt.

Optional protocols sit beside `Observer`, for observers that need more than
`RunInfo` and `EffectContext` carry: `RunInputs` (what a run was started with,
ADR 0044), `ContinuedRuns` (the state a run continues, ADR 0095),
`AgentSpans` (each agent's place in its run's trace, ADR 0061), and
`RunErrors`, `HumanWaits` and `EffectScopes` (a run that raised, when a human
wait's moments happened, and a context around a port call; ADR 0079).
"""

import copy
import logging
import time
from collections.abc import Generator, Sequence
from contextlib import AbstractContextManager, ExitStack, contextmanager
from types import TracebackType
from typing import Annotated, Protocol, runtime_checkable

from pydantic import AfterValidator, BaseModel, Field, JsonValue

from kernel.context import RunContext
from kernel.control import Boundary
from kernel.effects import (
    ApprovalRequest,
    Choice,
    Decision,
    Effect,
    EffectResult,
    Question,
    Usage,
)
from kernel.ids import RunScope
from kernel.ports import RunStatus
from kernel.version import VersionStamp

_log = logging.getLogger(__name__)


class EffectContext(BaseModel):
    thread_id: str
    run_id: str
    path: tuple[str, ...]
    attempt: int
    # An approval can show extra arguments. Its settlement also carries the
    # hash of the original call for observers that record it for replay.
    approval_call_hash: str | None = Field(default=None, exclude=True)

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

    def human_requested(
        self, ctx: EffectContext, request: ApprovalRequest | Question
    ) -> None:
        raise NotImplementedError

    def human_resolved(
        self,
        ctx: EffectContext,
        request: ApprovalRequest | Question,
        decision: Decision | Choice,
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
class ContinuedRuns(Protocol):
    """Optional beside `Observer`: the state a run continues (ADR 0095).

    When a run continues its thread, hosts call it right before `run_input`, on
    every segment, with `previous`: the final state of the thread's last run,
    which the root's brain starts from. An observer that replays runs (the E2
    `Recorder`) needs it, since the task alone no longer makes the start state.
    A run that starts fresh gets no call.
    """

    def run_continues(self, run: RunInfo, previous: dict[str, JsonValue]) -> None:
        raise NotImplementedError


@runtime_checkable
class RunBoundaries(Protocol):
    """Optional beside Observer: an input or stop that an inline host saw."""

    def run_boundary(self, scope: RunScope, boundary: Boundary) -> None:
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


@runtime_checkable
class RunErrors(Protocol):
    """Optional beside `Observer`: a run that raised instead of finishing (K2).

    Hosts call it once when a run ends by raising after `run_started`, with the
    exception's type name and message, before the exception reaches their
    caller; `run_finished` isn't called. A segment that may still be resumed
    (a kill, a lost fence) isn't a raised run, and neither is cancellation.
    """

    def run_raised(self, run: RunInfo, error_type: str, message: str) -> None:
        raise NotImplementedError


@runtime_checkable
class HumanWaits(Protocol):
    """Optional beside `Observer`: when each moment of a human wait happened.

    `human_asked` comes once per question, the first time it is asked, with the
    time the host stamped it; a question asked again (a later pause, a later
    round) doesn't repeat it. `human_answered` comes right after
    `human_resolved`, with the time the answer arrived (saved with it by a host
    that pauses). Times are seconds since the epoch, as `time.time()` counts.
    """

    def human_asked(
        self, ctx: EffectContext, request: ApprovalRequest | Question, at: float
    ) -> None:
        raise NotImplementedError

    def human_answered(
        self,
        ctx: EffectContext,
        request: ApprovalRequest | Question,
        decision: Decision | Choice,
        at: float,
    ) -> None:
        raise NotImplementedError


@runtime_checkable
class EffectScopes(Protocol):
    """Optional beside `Observer`: a context around a model or tool call.

    The step enters it right after `effect_started`, around the port call, and
    leaves it however the call ends, raised or cancelled included, before
    `effect_finished`. `Observers` nests every observer's scope, so they are
    left in the reverse order they were entered. A tracer makes its span
    current here, so what the call starts nests under it.
    """

    def effect_scope(
        self, ctx: EffectContext, effect: Effect
    ) -> AbstractContextManager[object]:
        raise NotImplementedError


class Observers(
    Observer,
    RunInputs,
    ContinuedRuns,
    RunBoundaries,
    AgentSpans,
    RunErrors,
    HumanWaits,
    EffectScopes,
):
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

    def run_continues(self, run: RunInfo, previous: dict[str, JsonValue]) -> None:
        for observer in self.observers:
            if isinstance(observer, ContinuedRuns):
                _call(observer, "run_continues", (run, previous))

    def run_boundary(self, scope: RunScope, boundary: Boundary) -> None:
        for observer in self.observers:
            if isinstance(observer, RunBoundaries):
                _call(observer, "run_boundary", (scope, boundary))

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

    def run_raised(self, run: RunInfo, error_type: str, message: str) -> None:
        for observer in self.observers:
            if isinstance(observer, RunErrors):
                _call(observer, "run_raised", (run, error_type, message))

    def human_asked(
        self,
        ctx: EffectContext,
        request: ApprovalRequest | Question,
        at: float | None = None,
    ) -> None:
        """`at` is when the host stamped the question; now if it can't tell."""
        args = (ctx, request, time.time() if at is None else at)
        for observer in self.observers:
            if isinstance(observer, HumanWaits):
                _call(observer, "human_asked", args)

    def human_answered(
        self,
        ctx: EffectContext,
        request: ApprovalRequest | Question,
        decision: Decision | Choice,
        at: float | None = None,
    ) -> None:
        """`at` is when the answer arrived; now if the host can't tell."""
        args = (ctx, request, decision, time.time() if at is None else at)
        for observer in self.observers:
            if isinstance(observer, HumanWaits):
                _call(observer, "human_answered", args)

    @contextmanager
    def effect_scope(self, ctx: EffectContext, effect: Effect) -> Generator[None]:
        with ExitStack() as stack:
            for observer in self.observers:
                if isinstance(observer, EffectScopes):
                    stack.enter_context(_Scope(observer, ctx, effect))
            yield

    def human_requested(
        self, ctx: EffectContext, request: ApprovalRequest | Question
    ) -> None:
        self._each("human_requested", ctx, request)

    def human_resolved(
        self,
        ctx: EffectContext,
        request: ApprovalRequest | Question,
        decision: Decision | Choice,
    ) -> None:
        self._each("human_resolved", ctx, request, decision)


class _Scope:
    """One observer's `effect_scope`, guarded like a callback: an error entering
    or leaving it is logged, and it never swallows the call's exception."""

    def __init__(self, observer: EffectScopes, ctx: EffectContext, effect: Effect):
        self.observer, self.args = observer, (ctx, effect)
        self.scope: AbstractContextManager[object] | None = None

    def __enter__(self) -> None:
        try:
            scope = self.observer.effect_scope(*copy.deepcopy(self.args))
            scope.__enter__()
            self.scope = scope
        except Exception:
            _log.warning(
                "observer %r failed in effect_scope", self.observer, exc_info=True
            )

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        traceback: TracebackType | None,
    ) -> bool:
        if self.scope is not None:
            try:
                self.scope.__exit__(kind, error, traceback)
            except Exception:
                _log.warning(
                    "observer %r failed leaving effect_scope",
                    self.observer,
                    exc_info=True,
                )
        return False


def _call(observer: object, callback: str, args: tuple[object, ...]) -> None:
    """One callback with its own copy of `args`; an exception is logged, not raised."""
    try:
        getattr(observer, callback)(*copy.deepcopy(args))
    except Exception:
        _log.warning("observer %r failed in %s", observer, callback, exc_info=True)
