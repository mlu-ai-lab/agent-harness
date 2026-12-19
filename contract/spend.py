"""Spend limits per user and per tenant, per UTC day and month (F8, #223, ADR 0113).

`SpendLimit` is one limit as configured on the Harness and the server. Spend is
counted in a `SpendStore`, which mirrors pydantic-ai-harness's batch spend store
(`BatchSpendStore`: every window of one call in one `add_many`, each entry with
a token so a re-run of the same step and attempt adds nothing twice); its plain
`SpendStore` is deprecated upstream and has no token (ADR 0117). Harness's
`PostgresSpendStore` and `InMemorySpendStore` are adapted in `ports/harness.py`;
`contract/sqlite.py` has the SQLite twin.

A window is named `<scope>:<window>` ("user:day", "tenant:month"); its store key
also holds the scope's id and the UTC period, as Harness's day and month keys do.
"""

from collections.abc import Awaitable, Callable, Mapping, Sequence
from contextvars import ContextVar
from decimal import Decimal
from typing import Annotated, Literal, Protocol

from pydantic import BaseModel, Field, JsonValue

from contract.charges import (
    ChargedResult,
    ModelSettlement,
    PrepareModelCall,
    SaveOutcome,
    failure_data,
    model_failure,
    model_result,
)
from kernel.context import RunContext
from kernel.control import CANCELLED, TIMEOUT, ModelStopped
from kernel.effects import (
    AskHuman,
    CallLLM,
    Choice,
    Decision,
    EffectResult,
    ModelFailure,
    Option,
    Question,
    Usage,
)
from kernel.ids import RunScope, child_scope, idempotency_key, parent_scope
from kernel.ports import (
    COST_SPENT,
    SPEND_STOP,
    ChargedFailure,
    MeteredCall,
    ModelRequest,
    ModelResult,
)

type Dollars = Annotated[Decimal, Field(gt=0, allow_inf_nan=False)]

_QUESTION_PREFIX = "Spend limit reached for "


def is_tenant_allowance(
    interrupt: Mapping[str, JsonValue], answer: Choice | Decision
) -> bool:
    """Identify a tenant spend grant from the persisted F8 interrupt."""
    ident, message = interrupt.get("id"), interrupt.get("message")
    if not isinstance(ident, str):
        return False
    _, separator, number = ident.rpartition("/spend:")
    return (
        isinstance(answer, Choice)
        and answer.option_id == "allow"
        and bool(separator)
        and number.isdecimal()
        and isinstance(message, str)
        and message.startswith(_QUESTION_PREFIX + "tenant this ")
    )


# An accrual has one tenant, including its allowance and deduplication rows.
# Keep that metadata out of the mirrored upstream batch store protocol.
spend_tenant: ContextVar[str | None] = ContextVar("spend_tenant", default=None)


class SpendLimit(BaseModel):
    scope: Literal["user", "tenant"]
    window: Literal["day", "month"]
    usd: Dollars
    ceiling: Dollars | None = None  # None: 2 x usd; always stops, never asks
    allow_usd: Dollars | None = None  # what "allow" adds; None: usd / 2
    overrides: dict[str, Dollars] = Field(default_factory=dict)  # id -> its own usd


class Spent(BaseModel):
    """What one window has counted (Harness's `Spent`)."""

    usd: Decimal = Decimal(0)
    tokens: int = 0
    requests: int = 0
    unpriced_requests: int = 0


class SpendEntry(BaseModel):
    """One window's share of one model call (Harness's `SpendEntry`)."""

    key: str
    usd: Decimal = Decimal(0)
    tokens: int = 0
    requests: int = 0
    unpriced: int = 0
    ttl_s: float | None = None  # how long the key may be kept; None: forever
    # The call this entry came from: an entry whose token the store has applied to
    # its key already adds nothing (a re-run of the same step and attempt).
    token: str | None = None


class SpendStore(Protocol):
    async def get_many(self, keys: Sequence[str]) -> Mapping[str, Spent]:
        """Each key's total; a key never written reads as zero."""
        raise NotImplementedError

    async def add_many(self, entries: Sequence[SpendEntry]) -> Mapping[str, Spent]:
        """Apply every entry in one transaction and return each key's new total."""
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
    "ask" the contract asks with a `Question` (id `<model effect id>/spend:<n>`,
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


# A guard can attribute a write to the check that admitted the call or
# displayed its question. ContextVars also carry it through guard decorators.
spend_at: ContextVar[float | None] = ContextVar("spend_at", default=None)


class WindowCheck(SpendCheck):
    """An internal check whose accounting period must survive a checkpoint."""

    at: float | None = None


class SpendCall(BaseModel):
    at: float | None
    usage: Usage | None = None


type CallJournal = Callable[[RunScope, list[SpendCall] | None], list[SpendCall]]
type AskSpend = Callable[[AskHuman], Awaitable[EffectResult]]


class _Round(BaseModel):
    check: WindowCheck | None = None
    answer: JsonValue = None
    failure: str | None = None
    message: str = ""
    charges: JsonValue = None
    lost: Usage = Usage()


class SpendStep:
    """Settle a model step under both the window limits and its run's cap."""

    failure_data = staticmethod(failure_data)

    def next_attempt(self, effect: CallLLM, scope: RunScope, attempt: int) -> int:
        return attempt

    def __init__(
        self,
        guard: SpendGuard,
        context: RunContext,
        *,
        settlement: ModelSettlement,
        save: SaveOutcome,
        ask: AskSpend,
        journal: CallJournal | None = None,
        tally: Callable[[tuple[str, ...], Usage], None] | None = None,
    ):
        self.guard, self.context, self.settlement = guard, context, settlement
        self.save, self.ask, self.journal, self.tally = save, ask, journal, tally
        self.questions = 0

    async def answer(
        self,
        effect: CallLLM,
        scope: RunScope,
        request: ModelRequest,
        prepare: PrepareModelCall,
    ) -> ModelResult:
        complete = prepare()
        number = self.questions
        while True:

            async def try_call() -> JsonValue:
                found = await self._round(effect, scope, request, complete)
                return found.model_dump(mode="json")

            outcome = _Round.model_validate(
                await self.save(child_scope(scope, f"spend-check:{number}"), try_call)
            )
            if outcome.failure is not None:
                kind = "retryable" if outcome.failure == "retryable" else "permanent"
                raise model_failure(kind, outcome.message, outcome.charges)
            if outcome.check is None:
                self.questions = number
                return model_result(outcome.answer)
            if self.tally is not None:
                self.tally(scope.path, outcome.lost)
            number += 1
            question = self._question(scope, outcome.check, number)
            answer = await self.ask(question)
            if answer.error == CANCELLED or answer.error == TIMEOUT:
                raise ChargedFailure(
                    "permanent", answer.error, outcome.lost, stop=answer.error
                )
            if answer.error_kind is not None:
                continue  # F9 expired the answer; ask again only if still needed.
            choice = Choice.model_validate(answer.value)
            if choice.option_id == "stop":
                raise ChargedFailure(
                    "permanent", SPEND_STOP, outcome.lost, spend_stopped=True
                )
            if choice.option_id == "allow":
                await self._allow(question, outcome.check)

    async def _round(
        self,
        effect: CallLLM,
        scope: RunScope,
        request: ModelRequest,
        complete: Callable[[], Awaitable[ModelResult]],
    ) -> _Round:
        try:
            return await self._call(effect, scope, request, complete)
        except ModelFailure as error:
            return _Round(
                failure=error.kind,
                message=str(error),
                charges=failure_data(error),
            )

    async def _call(
        self,
        effect: CallLLM,
        scope: RunScope,
        request: ModelRequest,
        complete: Callable[[], Awaitable[ModelResult]],
    ) -> _Round:
        journal = self.journal
        calls = journal(scope, None) if journal is not None else []
        lost = Usage()
        for attempt, call in enumerate(calls, 1):
            if call.usage is None:
                call.usage = self.settlement.lost_usage(effect, request)
                assert journal is not None
                journal(scope, calls)
            await self._charge(scope, call, attempt)
            lost += call.usage
        if (
            calls
            and isinstance(effect, MeteredCall)
            and (lost.cost_usd or Decimal(0)) >= effect.left
        ):
            raise ChargedFailure("permanent", COST_SPENT, lost, spent=True)
        if any(
            call.usage is not None and call.usage.cost_usd is None for call in calls
        ):
            raise ChargedFailure(
                "permanent", "Cannot price a lost model call for spend limits", lost
            )

        check = await self.guard.check(scope, self.context)
        read_stop = self.settlement.read_stop
        reason = read_stop() if read_stop is not None else None
        if reason is not None:
            raise ChargedFailure("permanent", reason, lost, stop=reason)

        if not isinstance(check, WindowCheck):
            check = WindowCheck.model_validate(check.model_dump())
        if check.verdict == "stop":
            raise ChargedFailure("permanent", SPEND_STOP, lost, spend_stopped=True)
        if check.verdict == "ask":
            return _Round(check=check, lost=lost)

        physical = SpendCall(at=check.at)
        calls.append(physical)
        if journal is not None:
            journal(scope, calls)  # the send may be billed even if it never returns
        try:
            result = await complete()
        except ModelStopped as error:
            physical.usage = self.settlement.lost_usage(effect, request)
            if journal is not None:
                journal(scope, calls)
            await self._charge(scope, physical, len(calls))
            raise ChargedFailure(
                "permanent", error.reason, lost + physical.usage, stop=error.reason
            ) from error
        except ModelFailure as error:
            if len(calls) == 1:
                raise
            raise ChargedFailure(error.kind, str(error), lost) from error
        physical.usage = result.usage
        if journal is not None:
            journal(scope, calls)  # persist the exact price before adding it to windows
        await self._charge(scope, physical, len(calls))
        if result.usage.cost_usd is None and not isinstance(effect, MeteredCall):
            raise ChargedFailure(
                "permanent", "Model has no price for spend limits", lost + result.usage
            )
        if len(calls) > 1:
            result = ChargedResult(**dict(result), lost=lost)
        return _Round(answer=result.model_dump(mode="json"))

    async def _charge(self, scope: RunScope, call: SpendCall, attempt: int) -> None:
        assert call.usage is not None
        period = spend_at.set(call.at)
        try:
            await self.guard.charge(scope, self.context, call.usage, attempt=attempt)
        finally:
            spend_at.reset(period)

    async def _allow(self, question: AskHuman, check: WindowCheck) -> None:
        window, usd = check.window, check.allow_usd
        assert window is not None and usd is not None

        async def apply() -> None:
            period = spend_at.set(check.at)
            try:
                await self.guard.allow(
                    idempotency_key(question.request.scope),
                    self.context,
                    window,
                    usd,
                )
            finally:
                spend_at.reset(period)

        await self.save(child_scope(question.request.scope, "allowance"), apply)

    @staticmethod
    def _question(scope: RunScope, check: SpendCheck, number: int) -> AskHuman:
        assert check.window is not None
        scope_name, period = check.window.split(":")
        ident = f"{scope.path[-1]}/spend:{number}"
        question_scope = child_scope(parent_scope(scope), ident)
        return AskHuman(
            effect_id=ident,
            request=Question(
                scope=question_scope,
                question_id="/".join(question_scope.path),
                text=(
                    f"{_QUESTION_PREFIX}{scope_name} this {period}: "
                    f"${check.spent_usd:f} of ${check.limit_usd:f}. "
                    f"Allow ${check.allow_usd:f} more?"
                ),
                options=[
                    Option(
                        id="allow",
                        label="Allow",
                        gets="Continue",
                        gives_up="Additional spend",
                    ),
                    Option(
                        id="stop",
                        label="Stop",
                        gets="Keep within the limit",
                        gives_up="End this run",
                    ),
                ],
                recommended="stop",
            ),
        )
