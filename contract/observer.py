"""Rich run notifications and isolated observer fan-out for hosts."""

import asyncio
import copy
import logging
import time
from collections.abc import Callable, Coroutine, Sequence
from contextlib import AbstractContextManager, ExitStack
from contextvars import Context, copy_context
from typing import Annotated, Any, Protocol, runtime_checkable

from pydantic import AfterValidator, BaseModel, Field, JsonValue

from contract.run_input import RunTask, task_text
from contract.version import VersionStamp
from kernel.context import RunContext
from kernel.control import Boundary
from kernel.effects import (
    ApprovalRequest,
    AskHuman,
    Choice,
    Decision,
    Effect,
    EffectResult,
    Question,
    Usage,
)
from kernel.ids import RunScope
from kernel.observer import EffectContext
from kernel.observer import Observer as EffectObserver
from kernel.ports import RunStatus

_log = logging.getLogger(__name__)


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


class Observer(EffectObserver, Protocol):
    """Run and human notifications in addition to the kernel effect callbacks."""

    def run_started(self, run: RunInfo) -> None:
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
    current here, so what the call starts nests under it. Cleanup receives a
    normal exit regardless of the call outcome; effect_finished reports results.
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
):
    """Every observer behind one call: copies in, nothing out, errors dropped."""

    def __init__(self, observers: Sequence[Observer] = ()):
        self.observers = tuple(observers)

    def _each(self, callback: str, *args: object) -> None:
        for observer in self.observers:
            _call(observer, callback, args)

    def run_started(self, run: RunInfo) -> None:
        self._each("run_started", run)

    def run_input(
        self, run: RunInfo, task: RunTask, max_cost_usd: float | None
    ) -> None:
        if isinstance(task, str):
            self._each("run_input", run, task, max_cost_usd)
            return
        text = task_text(task)
        for observer in self.observers:
            _call(
                observer,
                "run_message",
                (run, task, max_cost_usd),
                fallback=("run_input", (run, text, max_cost_usd)),
            )

    def run_continues(self, run: RunInfo, previous: dict[str, JsonValue]) -> None:
        self._each("run_continues", run, previous)

    def run_boundary(self, scope: RunScope, boundary: Boundary) -> None:
        self._each("run_boundary", scope, boundary)

    def agent_span(self, scope: RunScope, span: AgentSpan, stamp: VersionStamp) -> None:
        self._each("agent_span", scope, span, stamp)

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

    def ask_finished(
        self,
        ctx: EffectContext,
        effect: AskHuman,
        result: EffectResult,
        original: AskHuman,
    ) -> None:
        for observer in self.observers:
            _call(
                observer,
                "ask_finished",
                (ctx, effect, result, original),
                fallback=("effect_finished", (ctx, effect, result, Usage())),
            )

    def run_finished(self, run: RunInfo, outcome: RunStatus) -> None:
        self._each("run_finished", run, outcome)

    def run_raised(self, run: RunInfo, error_type: str, message: str) -> None:
        self._each("run_raised", run, error_type, message)

    def human_asked(
        self,
        ctx: EffectContext,
        request: ApprovalRequest | Question,
        at: float | None = None,
    ) -> None:
        """`at` is when the host stamped the question; now if it can't tell."""
        args = (ctx, request, time.time() if at is None else at)
        self._each("human_asked", *args)

    def human_answered(
        self,
        ctx: EffectContext,
        request: ApprovalRequest | Question,
        decision: Decision | Choice,
        at: float | None = None,
    ) -> None:
        """`at` is when the answer arrived; now if the host can't tell."""
        args = (ctx, request, decision, time.time() if at is None else at)
        self._each("human_answered", *args)

    async def around_call[T](
        self,
        ctx: EffectContext,
        effect: Effect,
        call: Callable[[], Coroutine[Any, Any, T]],
    ) -> T:
        """Keep instrumentation bindings in the port call's context.

        Each scope starts from the previous successful scope. A failed entry
        discards its bindings. Exits run in reverse order in the contexts
        where they entered, without access to the port's live exception.
        """
        context: Context | None = None
        with ExitStack() as stack:
            for observer in self.observers:
                local = copy_context() if context is None else context.copy()
                scope = local.run(_enter_scope, observer, (ctx, effect))
                if scope is not None:
                    context = local
                    stack.callback(local.run, _leave_scope, scope)
            if context is None:
                return await call()
            return await asyncio.create_task(call(), context=context.copy())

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


def _enter_scope(
    observer: Observer, args: tuple[EffectContext, Effect]
) -> AbstractContextManager[object] | None:
    try:
        if isinstance(observer, EffectScopes):
            scope = observer.effect_scope(*copy.deepcopy(args))
            scope.__enter__()
            return scope
    except Exception, asyncio.CancelledError:
        _log.warning("observer failed entering effect_scope", exc_info=True)
    return None


def _leave_scope(scope: AbstractContextManager[object]) -> None:
    try:
        scope.__exit__(None, None, None)
    except Exception, asyncio.CancelledError:
        _log.warning("observer failed leaving effect_scope", exc_info=True)


def _call(
    observer: object,
    callback: str,
    args: tuple[object, ...],
    *,
    fallback: tuple[str, tuple[object, ...]] | None = None,
) -> None:
    """Give each observer its own payload and context bindings."""

    def invoke() -> None:
        try:
            method = getattr(observer, callback, None)
            if method is None and fallback is not None:
                other, alternate_args = fallback
                alternate = getattr(observer, other, None)
                if alternate is not None:
                    alternate(*copy.deepcopy(alternate_args))
            elif method is not None:
                method(*copy.deepcopy(args))
        except Exception, asyncio.CancelledError:
            _log.warning("observer failed in %s", callback, exc_info=True)

    copy_context().run(invoke)


def report_settled(
    observers: Observers,
    watch: EffectContext,
    effect: AskHuman,
    result: EffectResult,
    at: float | None,
    *,
    original: AskHuman,
) -> None:
    """A host's ask step settled `effect`: the decision, if any, then the result.

    Hosts call this inside the ask step with the request as the human saw it
    and `at`, when the answer arrived (None: unknown, so now). A stale or
    expired answer has no decision, so only its result is reported. A
    question's answer is its `Choice` (F9).
    """
    if result.error_kind is None:
        request = effect.request
        answer: Decision | Choice = (
            Choice.model_validate(result.value)
            if isinstance(request, Question)
            else Decision.model_validate(result.value)
        )
        observers.human_resolved(watch, request, answer)
        observers.human_answered(watch, request, answer, at)
    if isinstance(original.request, ApprovalRequest):
        watch = watch.model_copy(
            update={"approval_call_hash": original.request.args_hash}
        )
    observers.ask_finished(watch, effect, result, original)
