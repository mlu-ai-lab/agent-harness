"""Record and replay (E2, ADR 0026, ADR 0039).

`Recorder` writes a `Recording` from `effect_finished`, inside the effect's
durable step (invariant 18). `ReplayModel` and `ReplayTools` serve one run's
recordings, the last attempt of each path, and never call out.

A replayed request whose hash differs from the recording's, or that has no
recording, raises `Diverged` with its path. `Diverged` is control flow, not an
error: it passes every `except Exception` on its way (the tool boundary turns
exceptions into tool errors), so the replay stops at the effect, before any port
below it could run. `RecordedDesk` settles each ask as the recorded run did.
`live_calls` counts the calls that reach a live port while a replay runs;
`MeteredModel`, `MeteredTools` and `MeteredHuman` are the live ports' counters.
"""

import json
import re
from collections.abc import Callable, Generator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from decimal import Decimal
from functools import cache
from hashlib import sha256
from typing import cast

from pydantic import BaseModel, JsonValue

from contract.approvals import ApprovalDesk
from contract.charges import (
    CallCeiling,
    model_failure,
    model_result,
)
from contract.observer import (
    AgentSpan,
    ContinuedRuns,
    Observer,
    RunBoundaries,
    RunInfo,
    RunInputs,
)
from contract.pinning import Pinner, PinStore, SkillCatalogue
from contract.recording import (
    RecordDetails,
    RecordedDecision,
    RecordedRun,
    Recording,
    RecordingStore,
    RunRecords,
    model_request_hash,
    tool_request_hash,
)
from contract.records import EffectRecord
from contract.run_input import RunTask
from contract.runs import StampLog
from contract.version import VersionStamp
from kernel.approval import args_hash, request_hash, request_id
from kernel.brain import Pins
from kernel.context import RunContext
from kernel.control import Boundary
from kernel.effects import (
    AgentResult,
    ApprovalRequest,
    AskHuman,
    CallLLM,
    CallTool,
    Choice,
    Decision,
    Effect,
    EffectResult,
    Question,
    RunAgent,
    ToolCall,
    ToolFailure,
    ToolSpec,
    Usage,
)
from kernel.ids import RunScope
from kernel.observer import EffectContext
from kernel.ports import (
    Finished,
    HumanPort,
    ModelPort,
    ModelRequest,
    ModelResult,
    RunStatus,
    ToolContext,
    ToolPort,
)
from ports.harness import HarnessRedactor

# The paths at which the replay running in this context diverged, if any.
_DIVERGED: ContextVar[list[tuple[str, ...]] | None] = ContextVar(
    "harness_replay_diverged", default=None
)
# The live-call counter of the replay running in this context, if any.
_METER: ContextVar[list[int] | None] = ContextVar("harness_replay_meter", default=None)


class Diverged(BaseException):
    """A replayed effect asks for something the recording doesn't hold."""

    def __init__(self, path: tuple[str, ...], why: str):
        super().__init__(f"{'/'.join(path)}: {why}")
        self.path = path


def _diverged(path: tuple[str, ...], why: str) -> Diverged:
    """The divergence at `path`, noted for `divergences` before it is raised."""
    seen = _DIVERGED.get()
    if seen is not None:
        seen.append(path)
    return Diverged(path, why)


@contextmanager
def divergences() -> Generator[Callable[[], tuple[str, ...] | None]]:
    """The first divergence a replay port raised in this context, in listed order.

    Every divergence counts, also one the run never saw: a sibling listed earlier
    can end the batch with a recorded `ModelFailure`, and a sub-agent's failure
    reaches its parent as a result, so the run can finish past a divergence.
    """
    seen: list[tuple[str, ...]] = []
    token = _DIVERGED.set(seen)
    try:
        yield lambda: min(seen, key=_position, default=None)
    finally:
        _DIVERGED.reset(token)


def _position(path: tuple[str, ...]) -> tuple[tuple[int, ...], ...]:
    """Where a path's effect stands in the run: turn, then listed index, per level.

    Effect ids are positional (`llm:<turn>`, `tool:<turn>.<index>`,
    `agent:<turn>.<index>`, `<tool id>/ask:<n>`), so their numbers order them.
    """
    return tuple(tuple(int(n) for n in re.findall(r"\d+", part)) for part in path)


@cache
def _secret_redactor() -> HarnessRedactor:
    return HarnessRedactor(secrets_only=True)


def redacted_recording(value: JsonValue) -> JsonValue:
    """Copy recording content with known secret patterns removed."""
    if isinstance(value, str):
        return _secret_redactor().redact(value)
    if isinstance(value, list):
        return [redacted_recording(item) for item in value]
    if isinstance(value, dict):
        return {
            _secret_redactor().redact(key): redacted_recording(item)
            for key, item in value.items()
        }
    return value


def _recorded_model_hash(
    messages: list[JsonValue], tools: list[ToolSpec], settings: dict[str, JsonValue]
) -> str:
    return model_request_hash(
        cast(list[JsonValue], redacted_recording(messages)),
        tools,
        cast(dict[str, JsonValue], redacted_recording(settings)),
    )


def _recorded_tool_hash(name: str, args: dict[str, JsonValue]) -> str:
    return tool_request_hash(name, cast(dict[str, JsonValue], redacted_recording(args)))


def _recorded_ask_hash(request: ApprovalRequest | Question) -> str:
    if isinstance(request, ApprovalRequest):
        args = cast(dict[str, JsonValue], redacted_recording(request.args))
        return (
            request.args_hash if args == request.args else args_hash(request.tool, args)
        )
    return request_hash(
        Question.model_validate(redacted_recording(request.model_dump(mode="json")))
    )


class Recorder(Observer, RunInputs, ContinuedRuns, RunBoundaries):
    """Writes every model and tool result to `store`; the other callbacks are unused.

    With a store that also keeps `RunRecords`, it records each run's input (from
    `run_input`, which every host calls, with the state from `run_continues`
    just before it when the run continues its thread) and how each ask settled
    (from the ask's `effect_finished`, stale ones too): what a replay needs
    besides the results.
    """

    def __init__(
        self,
        store: RecordingStore,
        *,
        model_cache: Callable[[dict[str, JsonValue]], JsonValue] | None = None,
        redact: bool = False,
        real_data: bool = False,
        completed: Callable[[str], None] | None = None,
    ):
        self.store = store
        self.model_cache = model_cache
        self.redact = redact
        self.real_data = real_data
        self.completed = completed
        self.plain_stamps: StampLog | None = None
        # The state each run continues, from `run_continues` to its `run_input`.
        self.continues: dict[str, dict[str, JsonValue]] = {}

    def run_started(self, run: RunInfo) -> None:
        pass

    def run_continues(self, run: RunInfo, previous: dict[str, JsonValue]) -> None:
        self.continues[run.run_id] = previous

    def run_input(
        self, run: RunInfo, task: RunTask, max_cost_usd: float | None
    ) -> None:
        previous = self.continues.pop(run.run_id, None)
        if isinstance(self.store, RunRecords):  # every segment; the first is kept
            self.store.begin(
                RecordedRun(
                    thread_id=run.thread_id,
                    run_id=run.run_id,
                    agent=run.agent,
                    task=cast(RunTask, redacted_recording(task)),
                    max_cost_usd=max_cost_usd,
                    context=run.context,
                    previous=cast(
                        dict[str, JsonValue] | None, redacted_recording(previous)
                    ),
                    redact=self.redact,
                    real_data=self.real_data,
                )
            )

    run_message = run_input

    def run_boundary(self, scope: RunScope, boundary: Boundary) -> None:
        keep = getattr(self.store, "keep_boundary", None)
        if keep is not None:
            keep(
                scope,
                Boundary.model_validate(
                    redacted_recording(boundary.model_dump(mode="json"))
                ),
            )

    def ask_finished(
        self,
        ctx: EffectContext,
        effect: AskHuman,
        result: EffectResult,
        original: AskHuman,
    ) -> None:
        self.effect_finished(ctx, effect, result, Usage(), original=original)

    def effect_started(self, ctx: EffectContext, effect: Effect) -> None:
        pass

    def effect_finished(
        self,
        ctx: EffectContext,
        effect: Effect,
        result: EffectResult,
        usage: Usage,
        *,
        original: AskHuman | None = None,
    ) -> None:
        cache = None
        request_redacted = False
        wire = cast(
            dict[str, JsonValue],
            redacted_recording(result.model_dump(mode="json", exclude={"status"})),
        )
        if isinstance(effect, CallLLM):
            kind = "model"
            label = "llm"
            arguments = effect.model_dump(mode="json", exclude={"kind", "effect_id"})
            request_hash = _recorded_model_hash(
                effect.messages, effect.tools, effect.settings
            )
            request_redacted = request_hash != model_request_hash(
                effect.messages, effect.tools, effect.settings
            )
            if self.model_cache is not None:
                cache = self.model_cache(effect.settings)
                if cache is not None:
                    cache = redacted_recording(cache)
                    request_hash = _with_cache(request_hash, cache)
        elif isinstance(effect, CallTool):
            kind = "tool"
            label = f"tool:{effect.call.name}"
            arguments = effect.call.args
            request_hash = _recorded_tool_hash(effect.call.name, effect.call.args)
            request_redacted = request_hash != tool_request_hash(
                effect.call.name, effect.call.args
            )
        elif isinstance(effect, AskHuman):
            self._settled(effect.request, result, ctx.approval_call_hash, original)
            kind, label, request_hash = "human", "human", ""
            arguments = effect.request.model_dump(mode="json")
        elif isinstance(effect, RunAgent):
            kind, label, request_hash = "agent", f"agent:{effect.agent}", ""
            arguments = effect.task
        else:
            return
        recording = None
        if kind in ("model", "tool"):
            recording = Recording(
                thread_id=ctx.thread_id,
                run_id=ctx.run_id,
                path=ctx.path,
                attempt=ctx.attempt,
                kind=kind,
                request_hash=request_hash,
                result={
                    **wire,
                    **({"redacted_request": True} if request_redacted else {}),
                    **({} if cache is None else {"request_cache": cache}),
                },
            )
        if isinstance(self.store, RecordDetails):
            self.store.put_effect(
                ctx,
                EffectRecord(
                    path="/".join(ctx.path),
                    kind=_secret_redactor().redact(label),
                    arguments=redacted_recording(arguments),
                    result=wire if result.error_kind is not None else wire.get("value"),
                    attempts=ctx.attempt,
                    cost_usd=usage.cost_usd,
                ),
                recording,
            )
        elif recording is not None:
            self.store.put(recording)

    def agent_span(self, scope: RunScope, span: AgentSpan, stamp: VersionStamp) -> None:
        if self.plain_stamps is not None:
            self.plain_stamps.put(scope, 0, stamp)
        if not scope.path and isinstance(self.store, RecordDetails):
            self.store.trace(scope.run_id, span.trace_id)

    def run_finished(self, run: RunInfo, outcome: RunStatus) -> None:
        if isinstance(outcome, Finished) and isinstance(self.store, RecordDetails):
            result = AgentResult.model_validate(
                redacted_recording(outcome.result.model_dump(mode="json"))
            )
            first = self.store.finish(run.run_id, result)
            if first and self.completed is not None:
                self.completed(run.run_id)

    def human_requested(
        self, ctx: EffectContext, request: ApprovalRequest | Question
    ) -> None:
        pass

    def human_resolved(
        self,
        ctx: EffectContext,
        request: ApprovalRequest | Question,
        decision: Decision | Choice,
    ) -> None:
        pass

    def _settled(
        self,
        request: ApprovalRequest | Question,
        result: EffectResult,
        approval_call_hash: str | None,
        original: AskHuman | None,
    ) -> None:
        """How one ask settled: its decision or a question's choice (F9), or
        stale when the result is an error."""
        if not isinstance(self.store, RunRecords):
            return
        scope = request.scope
        source = request if original is None else original.request
        stripped_hash = _recorded_ask_hash(source)
        bound_hash = approval_call_hash or request_hash(request)
        changed = stripped_hash != request_hash(source)
        decision = None
        if result.error_kind is None:
            answer = redacted_recording(result.value)
            if isinstance(request, Question):
                decision = Choice.model_validate(answer)
            else:
                decision = Decision.model_validate(answer)
                if changed:
                    decision = decision.model_copy(update={"args_hash": stripped_hash})
        self.store.decide(
            RecordedDecision(
                thread_id=scope.thread_id,
                run_id=scope.run_id,
                path=scope.path,
                approval_id=request_id(request),
                args_hash=stripped_hash if changed else bound_hash,
                decision=decision,
                stale=None
                if result.error is None
                else _secret_redactor().redact(result.error),
            )
        )


def _with_cache(request_hash: str, cache: JsonValue) -> str:
    return sha256(
        json.dumps([request_hash, cache], sort_keys=True).encode()
    ).hexdigest()


class _Served:
    """One run's recordings, the last attempt of each path, checked on every request."""

    def __init__(self, store: RecordingStore, run_id: str):
        self.last: dict[tuple[str, ...], Recording] = {}
        for recording in store.run(run_id):
            known = self.last.get(recording.path)
            if known is None or recording.attempt > known.attempt:
                self.last[recording.path] = recording

    def result(
        self,
        path: tuple[str, ...],
        kind: str,
        request_hash: str,
        redacted_hash: Callable[[], str],
    ) -> EffectResult:
        recording = self.last.get(path)
        if recording is None or recording.kind != kind:
            raise _diverged(path, f"no recorded {kind} call")
        # New model recordings keep the provider settings chosen during the
        # original run. Legacy recordings still use the unchanged E2 hash.
        if isinstance(recording.result, dict):
            if recording.result.get("redacted_request") is True:
                request_hash = redacted_hash()
            if (
                kind == "model"
                and (cache := recording.result.get("request_cache")) is not None
            ):
                request_hash = _with_cache(request_hash, cache)
        if recording.request_hash != request_hash:
            raise _diverged(path, f"the {kind} request differs from the recording")
        return EffectResult.model_validate(recording.result)


class ReplayModel(ModelPort):
    """Serves `run_id`'s model recordings by effect path; never calls out."""

    def __init__(self, store: RecordingStore, run_id: str):
        self.store, self.run_id = store, run_id
        self.served = _Served(store, run_id)

    async def complete(self, request: ModelRequest) -> ModelResult:
        result = self.served.result(
            request.path,
            "model",
            model_request_hash(request.messages, request.tools, request.settings),
            lambda: _recorded_model_hash(
                request.messages, request.tools, request.settings
            ),
        )
        if result.error_kind is not None:  # a recorded ModelFailure
            kind = "retryable" if result.error_kind == "retryable" else "permanent"
            raise model_failure(kind, result.error or "", result.value)
        return model_result(result.value)  # with any charge for lost calls


class ReplayTools(ToolPort):
    """Serves `run_id`'s tool recordings by effect path; never calls out."""

    def __init__(self, store: RecordingStore, run_id: str):
        self.store, self.run_id = store, run_id
        self.served = _Served(store, run_id)

    async def run(self, call: ToolCall, ctx: ToolContext) -> JsonValue:
        result = self.served.result(
            ctx.scope.path,
            "tool",
            tool_request_hash(call.name, call.args),
            lambda: _recorded_tool_hash(call.name, call.args),
        )
        if result.error_kind is not None:
            # The recording is the step's result after the whole pipeline. A
            # `retryable` got past the ledger only when nothing was sent, so it is
            # replayed as such, and every layer above returns the same error.
            raise ToolFailure(
                result.error_kind,
                result.error or "",
                nothing_sent=result.error_kind == "retryable",
            )
        return result.value


class RecordedDesk(ApprovalDesk):
    """The replay's ask step: each ask settles with the result the recorded run's
    did, found by its scope and approval id, and no human is asked (ADR 0080).

    A recorded decision answers it again, a denial with the same approver and
    message; a recorded choice answers a question again (F9). A recorded stale ask goes stale with the same error, so the kernel
    asks a gated call again under the next id, and a brain that asked the
    question itself folds the text it folded on the run. An ask with no
    recording, or for other arguments, is a divergence at its path.
    """

    def __init__(self, decisions: Sequence[RecordedDecision]):
        super().__init__(None)
        self.asks = {(d.path, d.approval_id): d for d in decisions}
        # The kernel retries stale approvals at the same path for the exact
        # same call. Older stale rows kept the shown hash, but the final
        # decision for that path already carries the original call hash.
        self.approval_hashes = {
            d.path: d.decision.args_hash
            for d in decisions
            if isinstance(d.decision, Decision)
        }

    def settle(
        self, effect: AskHuman, answer: object | None, now: float
    ) -> EffectResult:
        request = effect.request
        path, asked = request.scope.path, request_id(request)
        recorded = self.asks.get((path, asked))
        if recorded is None:
            raise _diverged(path, f"no recorded answer to {asked}")
        expected = recorded.args_hash
        if isinstance(request, ApprovalRequest):
            if isinstance(recorded.decision, Decision):
                expected = recorded.decision.args_hash
            elif recorded.decision is None:
                expected = self.approval_hashes.get(path, expected)
        current = request_hash(request)
        if expected != current and expected != _recorded_ask_hash(request):
            raise _diverged(path, "the question was recorded for other arguments")
        if recorded.decision is not None:
            value = recorded.decision.model_dump(mode="json")
            if isinstance(recorded.decision, Decision):
                value["args_hash"] = current
            return EffectResult(effect_id=effect.effect_id, value=value)
        return EffectResult(
            effect_id=effect.effect_id,
            error_kind="permanent"
            if recorded.stale in ("cancelled", "timeout")
            else "retryable",
            # A stale ask recorded before its error was kept (ADR 0044).
            error=recorded.stale or "Stale: the decision was for other arguments",
        )


class RecordedPins(Pinner):
    """The replay's pin step: each agent reads skills and tools it previously pinned.

    Pins hold every skill file, so a replay reads what the run read, whatever
    changed on disk since (C3). A skill the recorded pin lacks, which only a
    changed agent asks for, is pinned from the library as a new run would.
    """

    def __init__(
        self,
        library: SkillCatalogue | None,
        store: PinStore,
        *,
        recorded: PinStore,
        thread_id: str,
        run_id: str,
    ):
        super().__init__(library, store)
        self.recorded = recorded
        self.source = RunScope(thread_id=thread_id, run_id=run_id, path=())

    def _skills(self, scope: RunScope, skills: Sequence[str]) -> Pins:
        kept = self._original(scope).skills
        added = super()._skills(scope, [name for name in skills if name not in kept])
        available = {**kept, **added.skills}
        return Pins(skills={name: available[name] for name in skills})

    async def _list_tools(
        self, scope: RunScope, servers: Sequence[str], context: RunContext
    ) -> dict[str, list[ToolSpec]]:
        kept = self._original(scope).mcp
        if set(servers) - kept.keys():
            raise _diverged(scope.path, "No recorded pin for the requested MCP servers")
        return {name: kept[name] for name in servers}

    def _original(self, scope: RunScope) -> Pins:
        original = self.source.model_copy(update={"path": scope.path})
        return self.recorded.get(original) or Pins()


class ReplayReport(BaseModel):
    result: AgentResult | None  # None when the replay stopped at a divergence
    first_divergence: tuple[str, ...] | None
    live_calls: int


@contextmanager
def live_calls() -> Generator[Callable[[], int]]:
    """Count the calls a metered live port receives in this context while open."""
    count = [0]
    token = _METER.set(count)
    try:
        yield lambda: count[0]
    finally:
        _METER.reset(token)


def _tick() -> None:
    meter = _METER.get()
    if meter is not None:
        meter[0] += 1


class MeteredModel(ModelPort, CallCeiling):
    """`model`, counted by the replay (if any) whose context each call runs in."""

    def __init__(self, model: ModelPort):
        self.model = model

    async def complete(self, request: ModelRequest) -> ModelResult:
        _tick()
        return await self.model.complete(request)

    def ceiling(self, request: ModelRequest) -> Decimal | None:
        """The live port's ceiling for `request`, if it gives one (ADR 0078)."""
        if isinstance(self.model, CallCeiling):
            return self.model.ceiling(request)
        return None


class MeteredTools(ToolPort):
    """`tools`, counted by the replay (if any) whose context each call runs in."""

    def __init__(self, tools: ToolPort):
        self.tools = tools

    async def run(self, call: ToolCall, ctx: ToolContext) -> JsonValue:
        _tick()
        return await self.tools.run(call, ctx)


class MeteredHuman(HumanPort):
    """`human`, counted by the replay (if any) whose context each round runs in."""

    def __init__(self, human: HumanPort):
        self.human = human

    async def ask(
        self, requests: list[ApprovalRequest | Question]
    ) -> dict[str, Decision | Choice]:
        _tick()
        return await self.human.ask(requests)
