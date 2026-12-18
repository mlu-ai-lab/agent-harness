"""The bodies of durable steps, shared by every host (ADR 0009, ADR 0010, ADR 0013, ADR 0014).

A host counts the step's attempt as its first action, then calls `ToolStep.run`
inside the step it saves: ledger → tool through the pipeline's port wrappers,
with timeouts, classification and the only retry loop (invariant 13) at the tool.
A model call is `ModelStep.run`. A sub-agent is one step of its own (invariant
5): the host calls `AgentStep.run` inside it, and `AgentStep.start` for the root
agent. Every agent starts with its pin step, then its version step (K9), whose
saved start state its loop goes on from. Each body reports its effect to the
observers as it starts and finishes, so a replayed finished step reports nothing
(invariant 18). Each also writes its effect's UI events inside the step (C5,
invariant 14): a model's text and calls, a tool's result after the whole tool
pipeline (events come last, invariant 8), a sub-agent's start and end.
"""

import asyncio
import json
from collections.abc import Awaitable, Callable, Mapping, Sequence
from decimal import Decimal

from pydantic import BaseModel, JsonValue

from kernel.agent import (
    COST_SPENT,
    Agent,
    DelegationError,
    FailClosed,
    Registry,
    run_agent,
)
from kernel.brain import Brain, Pins
from kernel.charges import (
    ChargedFailure,
    ChargedResult,
    MeteredCall,
    failure_data,
    lost_charge,
    model_failure,
    model_result,
    step_cost,
)
from kernel.context import CredentialMissing, CredentialResolver, RunContext
from kernel.control import (
    ModelStopped,
    ReadStop,
    SaveStop,
    StopReason,
    WaitStop,
    timeout,
)
from kernel.effects import (
    AgentResult,
    ApprovalRequest,
    AskHuman,
    CallLLM,
    CallTool,
    Choice,
    Decision,
    EffectResult,
    ModelFailure,
    Question,
    RunAgent,
    ToolCall,
    ToolFailure,
    ToolSpec,
    Usage,
)
from kernel.events import Events
from kernel.ids import PIN, VERSION, RunScope, child_scope, idempotency_key
from kernel.observer import EffectContext, Observers
from kernel.pipeline import Extension, Pipeline
from kernel.ports import (
    ArgsValidator,
    CallCeiling,
    ModelPort,
    ModelRequest,
    ModelResult,
    Runtime,
    ToolContext,
    ToolPort,
)
from kernel.spend import SpendStep
from kernel.subagents import Delegation, Tally, outcome
from kernel.version import Started, started

type Mark = Callable[[RunScope], int]
"""A durable host's call marks: saves a mark for the model call about to start
at the scope, before it starts, and returns the calls marked there so far, this
one included (ADR 0062)."""


class _StoppedModel(BaseModel):
    """A dropped call's durable outcome, saved before its observer sees it."""

    stopped: StopReason
    lost: Usage | None = None


def _model_outcome(value: JsonValue) -> ModelResult | _StoppedModel:
    if isinstance(value, dict) and "stopped" in value:
        return _StoppedModel.model_validate(value)
    return model_result(value)


class ModelStep:
    """A model call through the pipeline's model wrappers; raises `ModelFailure`.

    `brain` shows the message as a UI sees it (its optional `show`), so the kernel
    never reads the message itself (invariant 15). `mark` is a durable host's
    call marks: a capped call (`MeteredCall`) is marked before it starts, so a
    step that runs again after a kill charges the calls it lost before it calls
    again (K11, ADR 0062), each at its request's ceiling when `model` gives one
    (`CallCeiling`, ADR 0078). Without it nothing is charged: a host that can't
    be resumed after a kill loses no call. The charge and the call run inside
    the step's kept outcome (`Events.kept`), so a step that kept its answer
    before a kill folds it, with the charge saved with it, and neither charges
    nor calls again (#129, #171).
    """

    def __init__(
        self,
        model: ModelPort,
        extensions: Sequence[Extension],
        observers: Observers | None = None,
        events: Events | None = None,
        brain: Brain | None = None,
        *,
        mark: Mark | None = None,
        count: Mark | None = None,
        read_stop: ReadStop | None = None,
        wait_stop: WaitStop | None = None,
        save_stop: SaveStop | None = None,
        replaying: bool = False,
    ):
        self.model = Pipeline(list(extensions)).wrap_model(model)
        self.ceiling = model.ceiling if isinstance(model, CallCeiling) else None
        self.observers = observers or Observers()
        self.events = events or Events(None)
        self.brain = brain
        self.mark, self.count = mark, count
        self.read_stop, self.wait_stop, self.save_stop = read_stop, wait_stop, save_stop
        self.replaying = replaying

    async def run(
        self,
        effect: CallLLM,
        scope: RunScope,
        attempt: int,
        *,
        spend: SpendStep | None = None,
    ) -> ModelResult:
        marks = 0
        if spend is None and isinstance(effect, MeteredCall) and self.mark is not None:
            marks = self.mark(scope) if self.count is None else self.count(scope) + 1
        # A host without an AttemptStore counts every attempt as 1; a capped
        # call's marks count its attempts, so a recording keeps each (#127).
        watch = EffectContext.at(scope, max(attempt, marks))
        self.observers.effect_started(watch, effect)
        request = ModelRequest(
            path=scope.path,
            messages=effect.messages,
            tools=effect.tools,
            settings=effect.settings,
        )

        try:
            if spend is None:
                result = await self._answer(
                    watch, effect, scope, request, max(marks - 1, 0)
                )
            else:
                limit = self._timeout(effect)

                async def complete() -> ModelResult:
                    with self.observers.effect_scope(watch, effect):
                        return await self._complete(request, limit)

                result, spend.questions = await spend.run(
                    effect, scope, request, complete, self.ceiling, spend.questions
                )
        except ModelFailure as failure:
            self._failed(watch, effect, failure)
            raise
        if self.brain is not None:
            self.events.model_said(scope, self.brain, result.message)
        # The value the brain folds (kernel/batch.py), so observers see the same.
        value = EffectResult(
            effect_id=effect.effect_id, value=result.model_dump(mode="json")
        )
        self.observers.effect_finished(watch, effect, value, step_cost(result))
        return result

    async def _answer(
        self,
        watch: EffectContext,
        effect: CallLLM,
        scope: RunScope,
        request: ModelRequest,
        lost: int,
    ) -> ModelResult:
        """The answer the step kept before a kill, if any, without calling the
        model (#171); otherwise charge the `lost` calls before calling again
        (ADR 0062), call, and keep that answer with their charge."""

        async def first() -> ModelResult | _StoppedModel:
            charge = Usage()
            metered = isinstance(effect, MeteredCall)
            reason = self.read_stop() if self.read_stop is not None else None
            if reason is not None:
                dropped = (
                    self._lost(effect, request, lost)[0] if lost and metered else None
                )
                return _StoppedModel(stopped=reason, lost=dropped)
            if lost and metered:
                charge, spent = self._lost(effect, request, lost)
                if spent:
                    raise ChargedFailure("permanent", COST_SPENT, charge, spent=True)
            limit = self._timeout(effect)
            try:
                with self.observers.effect_scope(watch, effect):
                    if metered and self.count is not None and self.mark is not None:
                        self.mark(scope)
                    result = await self._complete(request, limit)
            except ModelStopped as failure:
                if self.replaying:
                    raise
                dropped = self._lost(effect, request, lost + 1)[0] if metered else None
                return _StoppedModel(stopped=failure.reason, lost=dropped)
            except ModelFailure as failure:
                if not lost:
                    raise
                raise ChargedFailure(failure.kind, str(failure), charge) from failure
            return ChargedResult(**dict(result), lost=charge) if lost else result

        outcome = await self.events.kept(scope, first, _model_outcome)
        if isinstance(outcome, _StoppedModel):
            saved: dict[str, JsonValue] = {"stop": outcome.stopped}
            if outcome.lost is not None:
                saved["lost"] = outcome.lost.model_dump(mode="json")
            raise model_failure("permanent", outcome.stopped, saved)
        return outcome

    def _lost(
        self, effect: MeteredCall, request: ModelRequest, calls: int
    ) -> tuple[Usage, bool]:
        ceiling = self.ceiling(request) if self.ceiling is not None else None
        return lost_charge(effect, calls, ceiling)

    def _timeout(self, effect: CallLLM) -> float | None:
        try:
            return None if self.replaying else timeout(effect.settings.get("timeout_s"))
        except ValueError as error:
            raise ModelFailure("permanent", str(error)) from error

    async def _complete(
        self, request: ModelRequest, limit: float | None
    ) -> ModelResult:
        if self.wait_stop is None and limit is None:
            return await self.model.complete(request)
        call = asyncio.create_task(self.model.complete(request))
        stop = (
            None if self.wait_stop is None else asyncio.ensure_future(self.wait_stop())
        )
        pending = [call] if stop is None else [call, stop]
        try:
            done, _ = await asyncio.wait(
                pending, timeout=limit, return_when=asyncio.FIRST_COMPLETED
            )
            if call in done and (stop is None or stop not in done):
                return call.result()
            reason = "timeout" if stop is None or stop not in done else stop.result()
            if self.save_stop is not None:
                reason = self.save_stop(reason)
            raise ModelStopped(reason)
        finally:
            for task in pending:
                if not task.done():
                    task.cancel()
                task.add_done_callback(_retrieve)

    def _failed(
        self, watch: EffectContext, effect: CallLLM, failure: ModelFailure
    ) -> None:
        charged = isinstance(failure, ChargedFailure)
        failed = EffectResult(
            effect_id=effect.effect_id,
            value=failure_data(failure),
            error_kind=failure.kind,
            error=str(failure),
        )
        usage = failure.lost if charged else Usage()
        self.observers.effect_finished(watch, effect, failed, usage)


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
        observers: Observers | None = None,
        events: Events | None = None,
        *,
        context: RunContext | None = None,
        credentials: CredentialResolver | None = None,
        mcp_servers: Mapping[str, str] | None = None,
    ):
        self.tools = Pipeline(list(extensions)).wrap_tools(_Boundary(tools))
        self.observers = observers or Observers()
        self.events = events or Events(None)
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
            with self.observers.effect_scope(watch, effect):
                value = await self.tools.run(effect.call, ctx)
        except ToolFailure as failure:
            result = EffectResult(
                effect_id=effect.effect_id, error_kind=failure.kind, error=str(failure)
            )
        else:
            result = EffectResult(effect_id=effect.effect_id, value=value)
        # The events stage: after ledger, tool and redaction, inside the step. No
        # `kept` here: the ledger decides a replay's outcome, and keeping an earlier
        # `retryable` after a replay sent would break RetryableMeansNothingSent.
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
        except ToolFailure:
            raise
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
            raise ToolFailure(kind, f"tool raised {type(exc).__name__}: {exc}") from exc
        try:
            return json.loads(json.dumps(value, allow_nan=False))
        except TypeError, ValueError, RecursionError:
            raise ToolFailure("permanent", "non-JSON result") from None


class AgentStep:
    """An agent's run at a path: pin and version steps, own context, budget share,
    result mapping.

    The host supplies only what is engine-specific: `runtime(agent, scope,
    context)` builds the Runtime whose steps live under `scope.path`, acting for
    the run's context, `pin(scope, agent, context)` runs the durable pin step at
    `scope`, pinning the agent's skills and its MCP servers' tool lists with the
    run's credentials (C3, P3), and `version(scope, first)` the durable version
    step at `scope`, saving what `first()` returns (K9).
    """

    def __init__(
        self,
        registry: Registry,
        *,
        runtime: Callable[[Agent, RunScope, RunContext], Runtime],
        pin: Callable[[RunScope, Agent, RunContext], Awaitable[Pins]],
        version: Callable[[RunScope, Callable[[], Started]], Awaitable[Started]],
        validator: ArgsValidator | None = None,
        observers: Observers | None = None,
        events: Events | None = None,
    ):
        self.registry, self.runtime, self.pin = registry, runtime, pin
        self.version = version
        self.validator = validator
        self.observers = observers or Observers()
        self.events = events or Events(None)
        # Every agent's extensions, each once: those that list side effects (K4).
        unique = {id(e): e for a in registry.agents.values() for e in a.extensions}
        self.listings = Pipeline(list(unique.values()))

    async def start(
        self,
        agent: Agent,
        task: str,
        scope: RunScope,
        budget: int,
        cost: Decimal | None = None,
        context: RunContext | None = None,
        basis: Decimal | None = None,
        tally: Tally | None = None,
        previous: Mapping[str, JsonValue] | None = None,
        keep: Callable[[dict[str, JsonValue]], None] | None = None,
    ) -> AgentResult:
        """Run `agent` on `task` at `scope.path`: pin, stamp, then its own loop.

        `cost` is the run's cost cap, or a child's share of it, and `basis` what
        the child charges a lost model call until it saves one (ADR 0062).
        `tally` is the run's spend this execution, which a pausing host reports
        (ADR 0065); the same for every agent in the run.
        `context` is the run's context, the same for every agent in the run
        (K6). The result lists the side effects that ran or are unknown under
        `scope.path`, the root's too: a run that isn't done so the caller sees
        which irreversible actions already ran (K4, ADR 0027, ADR 0040), and a
        done one, contained calls included, as its record of them, when its
        ledger can list (ADR 0096).

        A host continuing its thread (ADR 0095) passes the root's `previous`
        state, which the version step starts from (`started`), and `keep`,
        which gets the root's final state if it ends done. Sub-agents get
        neither: each starts fresh.
        """
        context = context or RunContext()
        pins = await self.pin(child_scope(scope, PIN), agent, context)
        agent = agent.with_pins(pins)  # its MCP tools join; a clash fails closed
        first = await self.version(
            child_scope(scope, VERSION), lambda: started(agent, task, pins, previous)
        )
        result = await run_agent(
            agent,
            first.state,
            self.runtime(agent, scope, context),
            budget=budget,
            cost=cost,
            validator=self.validator,
            scope=scope,
            events=self.events,
            basis=basis,
            tally=tally,
            keep=keep,
        )
        try:
            listed = self.listings.side_effects(scope)
        except FailClosed:
            if result.status != "done":
                raise
            return result  # a ledger that can't list leaves a done run unlisted
        return result.model_copy(update={"side_effects": listed})

    async def run(
        self,
        effect: RunAgent,
        scope: RunScope,
        attempt: int,
        *,
        segment: int = 0,
        context: RunContext | None = None,
        tally: Tally | None = None,
    ) -> EffectResult:
        """The sub-agent step at `scope` (the parent's path plus the effect id).

        The child acts under its parent's `context`, unchanged (K6), and adds to
        the run's `tally` (ADR 0065).

        `segment` is the run's current segment: the step announces the sub-agent
        once per segment it runs in, and its end once (C5). A host whose step is
        paused announces the suspension itself; only it can tell a pause.
        """
        watch = EffectContext.at(scope, attempt)
        self.observers.effect_started(watch, effect)
        if not isinstance(effect, Delegation):
            raise FailClosed("A RunAgent reaches a host only through the kernel's gate")
        if scope.path[-1:] != (effect.effect_id,):
            raise ValueError(f"{effect.effect_id} can't run at {scope.path}")
        agent = self.registry.agents.get(effect.agent)
        if agent is None:
            raise DelegationError(f"{effect.agent!r} is not registered")
        self.events.subagent_started(scope, effect, segment)
        if effect.budget < 1:
            result = AgentResult(
                status="stopped", answer=None, steps=0, error="run step budget spent"
            )
        else:
            result = await self.start(
                agent,
                effect.task,
                scope,
                effect.budget,
                effect.cost,
                context,
                basis=effect.basis,
                tally=tally,
            )
        reported = outcome(effect.effect_id, result, result.side_effects)
        self.events.subagent_ended(scope, reported)
        self.observers.effect_finished(watch, effect, reported, Usage())
        return reported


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
    observers.effect_finished(watch, effect, result, Usage())
