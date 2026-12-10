"""Record and replay (E2, ADR 0026, ADR 0039).

`Recorder` writes a `Recording` from `effect_finished`, inside the effect's
durable step (invariant 18). `ReplayModel` and `ReplayTools` serve one run's
recordings, the last attempt of each path, and never call out.

A replayed request whose hash differs from the recording's, or that has no
recording, raises `Diverged` with its path. `Diverged` is control flow, not an
error: it passes every `except Exception` on its way (the tool boundary turns
exceptions into tool errors), so the replay stops at the effect, before any port
below it could run. `RecordedHuman` answers each question with the decision the
run recorded for it. `live_calls` counts the calls that reach a live port while
a replay runs; `metered_model` and `metered_tools` are the live ports' counters.
"""

import re
from collections.abc import Callable, Generator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar

from pydantic import BaseModel, JsonValue

from contract.pinning import Pinner, PinStore, SkillCatalogue
from contract.recording import (
    RecordedDecision,
    RecordedRun,
    Recording,
    RecordingStore,
    RunRecords,
    model_request_hash,
    tool_request_hash,
)
from kernel.brain import Pins
from kernel.effects import (
    AgentResult,
    ApprovalRequest,
    CallLLM,
    CallTool,
    Decision,
    Effect,
    EffectResult,
    ModelFailure,
    ToolCall,
    ToolFailure,
    Usage,
)
from kernel.ids import RunScope
from kernel.observer import EffectContext, Observer, RunInfo
from kernel.ports import (
    HumanPort,
    ModelPort,
    ModelRequest,
    ModelResult,
    RunStatus,
    ToolContext,
    ToolPort,
)

# What `Recorder.starting` was given, for the run that starts in this context.
_STARTING: ContextVar[tuple[str, float | None] | None] = ContextVar(
    "harness_recorder_starting", default=None
)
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


class Recorder(Observer):
    """Writes every model and tool result to `store`; the other callbacks are unused.

    With a store that also keeps `RunRecords`, it records each run's start (from
    `run_started`, with what `starting` was given) and every decision that
    settled a question (from `human_resolved`): what a replay needs besides the
    results.
    """

    def __init__(self, store: RecordingStore):
        self.store = store

    @contextmanager
    def starting(
        self, task: str, *, max_cost_usd: float | None = None
    ) -> Generator[None]:
        """The run started inside this block was asked `task` under `max_cost_usd`."""
        token = _STARTING.set((task, max_cost_usd))
        try:
            yield
        finally:
            _STARTING.reset(token)

    def run_started(self, run: RunInfo) -> None:
        start = _STARTING.get()
        if start is None or not isinstance(self.store, RunRecords):
            return  # a resumed segment: its run was recorded when it started
        task, max_cost_usd = start
        self.store.begin(
            RecordedRun(
                thread_id=run.thread_id,
                run_id=run.run_id,
                agent=run.agent,
                task=task,
                max_cost_usd=max_cost_usd,
            )
        )

    def effect_started(self, ctx: EffectContext, effect: Effect) -> None:
        pass

    def effect_finished(
        self, ctx: EffectContext, effect: Effect, result: EffectResult, usage: Usage
    ) -> None:
        if isinstance(effect, CallLLM):
            kind = "model"
            request_hash = model_request_hash(
                effect.messages, effect.tools, effect.settings
            )
        elif isinstance(effect, CallTool):
            kind = "tool"
            request_hash = tool_request_hash(effect.call.name, effect.call.args)
        else:  # a sub-agent is its effects; a question is its decision
            return
        self.store.put(
            Recording(
                thread_id=ctx.thread_id,
                run_id=ctx.run_id,
                path=ctx.path,
                attempt=ctx.attempt,
                kind=kind,
                request_hash=request_hash,
                result=result.model_dump(mode="json", exclude={"status"}),
            )
        )

    def run_finished(self, run: RunInfo, outcome: RunStatus) -> None:
        pass

    def human_requested(self, ctx: EffectContext, request: ApprovalRequest) -> None:
        pass

    def human_resolved(
        self, ctx: EffectContext, request: ApprovalRequest, decision: Decision
    ) -> None:
        if isinstance(self.store, RunRecords):
            scope = request.scope
            self.store.decide(
                RecordedDecision(
                    thread_id=scope.thread_id,
                    run_id=scope.run_id,
                    path=scope.path,
                    decision=decision,
                )
            )


class _Served:
    """One run's recordings, the last attempt of each path, checked on every request."""

    def __init__(self, store: RecordingStore, run_id: str):
        self.last: dict[tuple[str, ...], Recording] = {}
        for recording in store.run(run_id):
            known = self.last.get(recording.path)
            if known is None or recording.attempt > known.attempt:
                self.last[recording.path] = recording

    def result(
        self, path: tuple[str, ...], kind: str, request_hash: str
    ) -> EffectResult:
        recording = self.last.get(path)
        if recording is None or recording.kind != kind:
            raise _diverged(path, f"no recorded {kind} call")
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
        )
        if result.error_kind is not None:  # a recorded ModelFailure
            kind = "retryable" if result.error_kind == "retryable" else "permanent"
            raise ModelFailure(kind, result.error or "")
        return ModelResult.model_validate(result.value)


class ReplayTools(ToolPort):
    """Serves `run_id`'s tool recordings by effect path; never calls out."""

    def __init__(self, store: RecordingStore, run_id: str):
        self.store, self.run_id = store, run_id
        self.served = _Served(store, run_id)

    async def run(self, call: ToolCall, ctx: ToolContext) -> JsonValue:
        result = self.served.result(
            ctx.scope.path, "tool", tool_request_hash(call.name, call.args)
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


class RecordedHuman(HumanPort):
    """Answers each question with the decision the recorded run settled it with.

    Decisions are found by the gated call's effect path, so a recorded denial is
    denied again with the same approver and message. A question with no recorded
    decision, or for other arguments, is a divergence at that call.
    """

    def __init__(self, decisions: Sequence[RecordedDecision]):
        self.decisions = {d.path: d.decision for d in decisions}

    async def ask(self, requests: list[ApprovalRequest]) -> dict[str, Decision]:
        answers = {}
        for request in requests:
            path = request.scope.path
            decision = self.decisions.get(path)
            if decision is None:
                raise _diverged(path, "no recorded decision")
            if decision.args_hash != request.args_hash:
                raise _diverged(path, "the decision was recorded for other arguments")
            answers[request.approval_id] = decision
        return answers


class RecordedPins(Pinner):
    """The replay's pin step: each agent reads the skills its recorded run pinned.

    Pins hold every skill file, so a replay reads what the run read, whatever
    changed on disk since (C3). A skill the recorded pin lacks, which only a
    changed agent asks for, is pinned from the library as a new run would.
    """

    def __init__(
        self,
        library: SkillCatalogue,
        store: PinStore,
        *,
        recorded: PinStore,
        thread_id: str,
        run_id: str,
    ):
        super().__init__(library, store)
        self.recorded = recorded
        self.source = RunScope(thread_id=thread_id, run_id=run_id, path=())

    def pin(self, scope: RunScope, skills: Sequence[str]) -> Pins:
        pinned = self.store.get(scope)
        if pinned is not None:
            return pinned
        original = self.source.model_copy(update={"path": scope.path})
        kept = (self.recorded.get(original) or Pins()).skills
        added = self.library.snapshot([name for name in skills if name not in kept])
        available = {**kept, **added.skills}
        pins = Pins(skills={name: available[name] for name in skills})
        self.store.put(scope, pins)
        return self.store.get(scope) or pins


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


class _MeteredModel(ModelPort):
    def __init__(self, model: ModelPort):
        self.model = model

    async def complete(self, request: ModelRequest) -> ModelResult:
        _tick()
        return await self.model.complete(request)


class _MeteredTools(ToolPort):
    def __init__(self, tools: ToolPort):
        self.tools = tools

    async def run(self, call: ToolCall, ctx: ToolContext) -> JsonValue:
        _tick()
        return await self.tools.run(call, ctx)


class _MeteredHuman(HumanPort):
    def __init__(self, human: HumanPort):
        self.human = human

    async def ask(self, requests: list[ApprovalRequest]) -> dict[str, Decision]:
        _tick()
        return await self.human.ask(requests)


def metered_human(human: HumanPort | None) -> HumanPort | None:
    """`human`, counted by the replay (if any) whose context each round runs in."""
    return None if human is None else _MeteredHuman(human)


def metered_model(model: ModelPort) -> ModelPort:
    """`model`, counted by the replay (if any) whose context each call runs in."""
    return _MeteredModel(model)


def metered_tools(tools: ToolPort) -> ToolPort:
    """`tools`, counted by the replay (if any) whose context each call runs in."""
    return _MeteredTools(tools)
