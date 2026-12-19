from collections.abc import Awaitable, Callable, Mapping, Sequence
from decimal import Decimal
from typing import Any, Literal, Protocol, runtime_checkable

from pydantic import BaseModel, Field, JsonValue, PrivateAttr, SecretStr

from kernel.brain import Brain
from kernel.context import (
    CredentialMissing,
    CredentialResolver,
    RunContext,
    lookup,
)
from kernel.control import StopReason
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
    ToolSpec,
    Usage,
)
from kernel.ids import RunScope


class ModelRequest(BaseModel):
    path: tuple[str, ...]
    messages: list[JsonValue]
    tools: list[ToolSpec] = Field(default_factory=list)
    settings: dict[str, JsonValue] = Field(default_factory=dict)


class ModelResult(BaseModel):
    message: JsonValue
    finish_reason: str | None = None
    usage: Usage = Field(default_factory=Usage)
    response_id: str | None = None
    model: str | None = None  # the model that answered (may be a fallback)

    @property
    def total_usage(self) -> Usage:
        return self.usage


COST_SPENT = "cost budget spent"
SPEND_STOP = "spend limit reached"

type FailureKind = Literal["retryable", "permanent"]


class MeteredCall(CallLLM):
    """A capped agent's `CallLLM` as the gate hands it to a host.

    Brains emit plain `CallLLM`; only the gate builds a `MeteredCall`, as it
    builds a `Delegation`. `left` is what the call may draw on: what the agent
    has left under its cap, less its batch's cost shares. `basis` is what one
    lost call is charged: the most any saved model call of the agent has cost,
    its parent's included when it was delegated; None before any.
    """

    left: Decimal
    basis: Decimal | None = None


class SpendCallEffect(CallLLM):
    """A window-metered call without a cap, carrying the price basis."""

    basis: Decimal | None = None


class ChargedResult(ModelResult):
    """A model step's answer after calls it lost to kills: `usage` is the call
    that answered, `lost` the charge for the lost ones."""

    lost: Usage

    @property
    def total_usage(self) -> Usage:
        return self.usage + self.lost


class ChargedFailure(ModelFailure):
    """A model step that ended without an answer but still cost: `lost` is the
    charge for the calls it lost to kills. `spent` means the charge spent what
    the call could draw on, so the step never called the model."""

    def __init__(
        self,
        kind: FailureKind,
        message: str,
        lost: Usage,
        *,
        spent: bool = False,
        spend_stopped: bool = False,
        stop: StopReason | None = None,
    ):
        super().__init__(kind, message)
        self.lost, self.spent = lost, spent
        self.spend_stopped, self.stop = spend_stopped, stop


type AddUsage = Callable[[tuple[str, ...], Usage], None]
type PrepareModelCall = Callable[[], Callable[[], Awaitable[ModelResult]]]


class ModelAccounting(Protocol):
    """Settle one durable model step and describe failures to its observers."""

    def next_attempt(self, effect: CallLLM, scope: RunScope, attempt: int) -> int: ...

    async def answer(
        self,
        effect: CallLLM,
        scope: RunScope,
        request: ModelRequest,
        prepare: PrepareModelCall,
    ) -> ModelResult: ...

    def failure_data(self, failure: ModelFailure) -> dict[str, JsonValue] | None: ...


class ToolContext(BaseModel):
    scope: RunScope
    idempotency_key: str
    attempt: int
    spec: ToolSpec
    run_context: RunContext = Field(default_factory=RunContext)  # K6
    mcp_server: str | None = None  # trusted routing from the run's pin
    # The host's resolver: never dumped or shown, so never saved (K6).
    _credentials: CredentialResolver | None = PrivateAttr(default=None)

    def __init__(self, *, credentials: CredentialResolver | None = None, **data: Any):
        super().__init__(**data)
        self._credentials = credentials

    async def secret(self, name: str) -> SecretStr:
        """The host's resolver for `run_context.credentials`, at the moment of use.

        Raises `CredentialMissing` naming the handle and `name`, never the
        resolver's own message, which could quote what it found.
        """
        handle = self.run_context.credentials
        whose = (
            "no credentials handle" if handle is None else f"credentials {handle.ref!r}"
        )
        if self._credentials is None:
            raise CredentialMissing(f"no credential resolver for {name!r} ({whose})")
        try:
            return await lookup(
                self._credentials,
                handle,
                name,
                thread_id=self.scope.thread_id,
                run_id=self.scope.run_id,
                tenant_id=self.run_context.tenant_id,
            )
        except CredentialMissing:
            raise CredentialMissing(f"no secret {name!r} for {whose}") from None


class Finished(BaseModel):
    run_id: str
    result: AgentResult


class Paused(BaseModel):
    run_id: str
    segment: int
    requests: list[ApprovalRequest | Question]  # questions from F9 (#132)
    # What the run has spent up to the pause, counted again from its saved
    # results on every execution and never saved (K11, ADR 0065).
    usage: Usage = Field(default_factory=Usage)


type RunStatus = Finished | Paused


class ModelPort(Protocol):
    async def complete(self, request: ModelRequest) -> ModelResult:
        raise NotImplementedError


@runtime_checkable
class CallCeiling(Protocol):
    """Optional beside `ModelPort`: the most one request can cost (ADR 0078).

    A bound, not an estimate: `ceiling(request)` must be at least what the
    provider bills for that request, whatever it answers; None when the port
    can't bound it. A model step charges each call a kill lost at its ceiling,
    since a lost call is the same request again (K11).
    """

    def ceiling(self, request: ModelRequest) -> Decimal | None:
        raise NotImplementedError


class SpendCheck(BaseModel):
    """What a spend guard says before a model call (F8, #223, ADR 0113)."""

    verdict: Literal["ok", "ask", "stop"]
    spent_usd: Decimal | None = None
    limit_usd: Decimal | None = None
    allow_usd: Decimal | None = None  # what "allow" would add
    window: str | None = None  # "user:day", "tenant:month", ...


class SpendGuard(Protocol):
    """Optional beside `ModelPort`: spend limits across runs (F8, #223, ADR 0113).

    A host given one runs `check` in a durable step before each model call: at
    "ask" the kernel pauses with a `Question` (id `<model effect id>/spend:<n>`,
    options allow and stop); at "stop" the agent ends `stopped`, error "spend
    limit reached". `charge` runs inside the model step, idempotent per (scope,
    attempt); `cost` is the step's cost, lost-call charge included (K11).
    """

    async def check(self, scope: RunScope, context: RunContext) -> SpendCheck:
        raise NotImplementedError

    async def charge(
        self, scope: RunScope, context: RunContext, cost: Usage, *, attempt: int
    ) -> None:
        raise NotImplementedError

    async def allow(
        self, question_id: str, context: RunContext, window: str, usd: Decimal
    ) -> None:
        """Idempotent per question id."""
        raise NotImplementedError


class ToolPort(Protocol):
    async def run(self, call: ToolCall, ctx: ToolContext) -> JsonValue:
        raise NotImplementedError


class HumanPort(Protocol):
    async def ask(
        self, requests: list[ApprovalRequest | Question]
    ) -> dict[str, Decision | Choice]:
        raise NotImplementedError


class ArgsValidator(Protocol):
    def validate(
        self, schema: dict[str, JsonValue], args: dict[str, JsonValue]
    ) -> list[str]:
        raise NotImplementedError


type SaveOutcome = Callable[
    [RunScope, Callable[[], Awaitable[JsonValue]]], Awaitable[JsonValue]
]
"""A host saves a step's outcome and returns it on replay without running it again."""


class GateEvents(Protocol):
    """Emissions at the kernel's tool gate, separate from effect observers."""

    def announce_effect(
        self, scope: RunScope, path: Sequence[str], effect: CallTool | RunAgent
    ) -> None: ...

    def result(
        self,
        scope: RunScope,
        path: Sequence[str],
        call_id: str | None,
        result: EffectResult,
    ) -> None: ...


class StepEvents(GateEvents, Protocol):
    """Emissions at the model and sub-agent step boundaries."""

    def model_said(self, scope: RunScope, brain: Brain, message: JsonValue) -> None: ...

    def subagent_started(
        self, scope: RunScope, effect: RunAgent, segment: int
    ) -> None: ...

    def subagent_ended(self, scope: RunScope, outcome: EffectResult) -> None: ...


class EventSink(Protocol):
    def emit(self, scope: RunScope, key: str, event: dict[str, JsonValue]) -> None:
        raise NotImplementedError


class Runtime(Protocol):
    def llm(self, effect: CallLLM) -> Awaitable[ModelResult]:
        raise NotImplementedError

    def tool(self, effect: CallTool) -> Awaitable[EffectResult]:
        raise NotImplementedError

    def agent(self, effect: RunAgent) -> Awaitable[EffectResult]:
        raise NotImplementedError

    def ask(self, effects: list[AskHuman]) -> Awaitable[list[EffectResult]]:
        raise NotImplementedError

    def is_control_flow(self, exc: BaseException) -> bool:
        raise NotImplementedError


class NoActiveRun(RuntimeError):
    """Input for a thread with no unfinished run (K10): nothing to steer or follow."""


class Host(Protocol):
    async def start(
        self,
        thread_id: str,
        agent: str,
        task: str,
        *,
        max_cost_usd: float | None = None,
        context: RunContext | None = None,  # None: RunContext(); saved with the run id
        timeout_s: float
        | None = None,  # K10: the agent's own timeout_s, if tighter, wins
    ) -> RunStatus:
        raise NotImplementedError

    async def resume(
        self,
        thread_id: str,
        answers: Mapping[str, Decision | Choice],  # by approval id or question id
        *,
        accept_new_version: bool = False,
    ) -> RunStatus:
        raise NotImplementedError

    async def send_input(
        self,
        thread_id: str,
        message: JsonValue,
        *,
        kind: Literal["steer", "follow_up"],
    ) -> None:
        """Save `message` in the thread's inbox (K10): a steer joins after the current
        step, a follow-up when the root agent would end. Raises NoActiveRun when the
        thread has no unfinished run."""
        raise NotImplementedError

    async def cancel(self, thread_id: str) -> None:
        """Stop the thread's run at its next step boundary, error "cancelled"; a
        paused run ends now, its questions denied as cancelled (K10)."""
        raise NotImplementedError

    async def fork(self, thread_id: str, *, from_step: int) -> RunStatus:
        """A new thread and run id with the same run context; the root agent's
        first `from_step` turns (their sub-agents included) are reused from the
        saved steps or the recording, the rest run live on the current code (S8,
        #51, ADR 0088). The original thread is unchanged."""
        raise NotImplementedError
