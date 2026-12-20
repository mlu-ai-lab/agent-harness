"""Effect dispatch and admission shared by the runtime adapters."""

import asyncio
import json
from collections.abc import Awaitable, Callable, Coroutine, Mapping, Sequence
from decimal import Decimal
from functools import partial
from typing import Any, Protocol

from pydantic import JsonValue

from kernel.agent import Agent, DelegationError, FailClosed, Registry
from kernel.context import CredentialMissing, CredentialResolver, RunContext
from kernel.control import ModelStopped, SaveStop, WaitStop
from kernel.effects import (
    AgentResult,
    CallLLM,
    CallTool,
    EffectResult,
    RunAgent,
    ToolCall,
    ToolFailure,
    ToolSpec,
    Usage,
)
from kernel.ids import RunScope, idempotency_key
from kernel.observer import NO_OBSERVER, EffectContext, Observer
from kernel.pipeline import Extension, Pipeline
from kernel.ports import (
    AddUsage,
    GateEvents,
    ModelPort,
    ModelRequest,
    ModelResult,
    ToolContext,
    ToolPort,
    _redact_credentials,
)
from kernel.subagents import Delegation


class EffectCall(Protocol):
    """Run a port call with any instrumentation the host supplies."""

    def __call__[T](
        self,
        ctx: EffectContext,
        effect: CallLLM | CallTool,
        call: Callable[[], Coroutine[Any, Any, T]],
        /,
    ) -> Awaitable[T]: ...


async def direct_call[T](
    ctx: EffectContext,
    effect: CallLLM | CallTool,
    call: Callable[[], Coroutine[Any, Any, T]],
) -> T:
    return await call()


async def dispatch_model(
    model: ModelPort,
    request: ModelRequest,
    limit: float | None,
    wait_stop: WaitStop | None,
    save_stop: SaveStop | None,
) -> ModelResult:
    """Call the model within the run's timeout and stop boundary."""
    if wait_stop is None and limit is None:
        return await model.complete(request)
    call = asyncio.create_task(model.complete(request))
    stop = None if wait_stop is None else asyncio.ensure_future(wait_stop())
    pending = [call] if stop is None else [call, stop]
    try:
        done, _ = await asyncio.wait(
            pending, timeout=limit, return_when=asyncio.FIRST_COMPLETED
        )
        if call in done and (stop is None or stop not in done):
            return call.result()
        reason = "timeout" if stop is None or stop not in done else stop.result()
        if save_stop is not None:
            reason = save_stop(reason)
        raise ModelStopped(reason)
    finally:
        for task in pending:
            if not task.done():
                task.cancel()
            task.add_done_callback(_retrieve)


def _retrieve(task: asyncio.Future) -> None:
    # A provider can take time to unwind after cancellation. Its late answer
    # cannot re-enter a step whose stopped outcome has already been saved.
    if not task.cancelled():
        task.exception()


class ToolStep:
    """A tool call through the pipeline, for one run: each call's `ToolContext`
    carries the run's `context` and asks `credentials` for secrets (K6)."""

    def __init__(
        self,
        tools: ToolPort,
        extensions: Sequence[Extension],
        observers: Observer | None = None,
        events: GateEvents | None = None,
        *,
        effect_call: EffectCall = direct_call,
        context: RunContext | None = None,
        credentials: CredentialResolver | None = None,
        mcp_servers: Mapping[str, str] | None = None,
    ):
        self.tools = Pipeline(list(extensions)).wrap_tools(_Boundary(tools))
        self.observers = NO_OBSERVER if observers is None else observers
        self.effect_call = effect_call
        self.events = events
        self.context = context or RunContext()
        self.credentials = credentials
        self.mcp_servers = mcp_servers or {}

    async def run(
        self, effect: CallTool, scope: RunScope, spec: ToolSpec, attempt: int
    ) -> EffectResult:
        """`attempt` is the step's durable attempt number (AttemptStore.increment)."""
        watch = EffectContext.at(scope, attempt)
        self.observers.effect_started(watch, effect)
        ctx = ToolContext(
            scope=scope,
            idempotency_key=idempotency_key(scope),
            attempt=attempt,
            spec=spec,
            run_context=self.context,
            credentials=self.credentials,
            mcp_server=self.mcp_servers.get(spec.name),
        )
        try:
            value = await self.effect_call(
                watch, effect, partial(self.tools.run, effect.call, ctx)
            )
        except ToolFailure as failure:
            result = EffectResult(
                effect_id=effect.effect_id, error_kind=failure.kind, error=str(failure)
            )
        else:
            result = EffectResult(effect_id=effect.effect_id, value=value)
        # The events stage: after ledger, tool and redaction, inside the step. No
        # `kept` here: the ledger decides a replay's outcome, and keeping an earlier
        # `retryable` after a replay sent would break RetryableMeansNothingSent.
        if self.events is not None:
            self.events.result(scope, scope.path, effect.call.id, result)
        self.observers.effect_finished(watch, effect, result, Usage())
        return result


class _Boundary(ToolPort):
    """Innermost wrapper: every extension above it sees a JSON value or a ToolFailure.

    Retries `retryable` up to `max_attempts` only when repeating is harmless: a read,
    or a port that guarantees nothing was sent. The ledger above sees one outcome.
    """

    def __init__(self, tools: ToolPort):
        self.tools = tools

    async def run(self, call: ToolCall, ctx: ToolContext) -> JsonValue:
        for remaining in reversed(range(max(1, ctx.spec.max_attempts))):
            try:
                return await self._once(call, ctx)
            except ToolFailure as failure:
                harmless = ctx.spec.risk == "read" or failure.nothing_sent
                if failure.kind != "retryable" or not harmless or remaining == 0:
                    raise
        raise AssertionError("unreachable")

    async def _once(self, call: ToolCall, ctx: ToolContext) -> JsonValue:
        read = ctx.spec.risk == "read"
        try:
            value = await asyncio.wait_for(
                self.tools.run(call, ctx), ctx.spec.timeout_s
            )
        except ToolFailure as failure:
            if not ctx._resolved_secrets:
                raise
            message = _redact_credentials(str(failure), ctx._resolved_secrets)
            raise ToolFailure(
                failure.kind, str(message), nothing_sent=failure.nothing_sent
            ) from None
        except TimeoutError:
            # The request may have been sent (K5).
            kind = "retryable" if read else "unknown_outcome"
            raise ToolFailure(kind, "tool timed out") from None
        except CredentialMissing as missing:
            # Retrying won't create a credential; the message names the handle
            # and the name, never a value (K6).
            raise ToolFailure("permanent", str(missing)) from None
        except Exception as exc:
            kind = "permanent" if read else "unknown_outcome"
            message = f"tool raised {type(exc).__name__}: {exc}"
            if ctx._resolved_secrets:
                message = str(_redact_credentials(message, ctx._resolved_secrets))
                raise ToolFailure(kind, message) from None
            raise ToolFailure(kind, message) from exc
        try:
            value = json.loads(json.dumps(value, allow_nan=False))
            return _redact_credentials(value, ctx._resolved_secrets)
        except TypeError, ValueError, RecursionError:
            raise ToolFailure("permanent", "non-JSON result") from None


def admit_child(
    registry: Registry,
    effect: RunAgent,
    scope: RunScope,
) -> tuple[Agent, Delegation]:
    if not isinstance(effect, Delegation):
        raise FailClosed("A RunAgent reaches a host only through the kernel's gate")
    if scope.path[-1:] != (effect.effect_id,):
        raise ValueError(f"{effect.effect_id} can't run at {scope.path}")
    agent = registry.agents.get(effect.agent)
    if agent is None:
        raise DelegationError(f"{effect.agent!r} is not registered")
    return agent, effect


class StartChild(Protocol):
    def __call__(
        self,
        agent: Agent,
        task: str,
        scope: RunScope,
        budget: int,
        cost: Decimal | None,
        context: RunContext | None,
        *,
        basis: Decimal | None,
        tally: AddUsage | None,
    ) -> Awaitable[AgentResult]: ...


async def dispatch_child(
    effect: Delegation,
    agent: Agent,
    scope: RunScope,
    start: StartChild,
    *,
    context: RunContext | None,
    tally: AddUsage | None,
) -> AgentResult:
    if effect.budget < 1:
        return AgentResult(
            status="stopped", answer=None, steps=0, error="run step budget spent"
        )
    return await start(
        agent,
        effect.task,
        scope,
        effect.budget,
        effect.cost,
        context,
        basis=effect.basis,
        tally=tally,
    )
