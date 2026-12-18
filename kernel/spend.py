"""Durable spend rounds around a model effect, including F9 decisions."""

from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from decimal import Decimal

from pydantic import BaseModel, JsonValue

from kernel.charges import (
    COST_SPENT,
    SPEND_STOP,
    ChargedFailure,
    ChargedResult,
    MeteredCall,
    failure_data,
    lost_charge,
    model_failure,
    model_result,
)
from kernel.context import RunContext
from kernel.control import CANCELLED, TIMEOUT, ModelStopped, ReadStop
from kernel.effects import (
    AskHuman,
    CallLLM,
    Choice,
    EffectResult,
    ModelFailure,
    Option,
    Question,
    Usage,
)
from kernel.events import Keep
from kernel.ids import RunScope, child_scope, idempotency_key, parent_scope
from kernel.ports import ModelRequest, ModelResult, SpendCheck, SpendGuard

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
    def __init__(
        self,
        guard: SpendGuard,
        context: RunContext,
        *,
        save: Keep,
        ask: AskSpend,
        journal: CallJournal | None = None,
        tally: Callable[[tuple[str, ...], Usage], None] | None = None,
        read_stop: ReadStop | None = None,
    ):
        self.guard, self.context = guard, context
        self.save, self.ask, self.journal, self.tally = save, ask, journal, tally
        self.read_stop = read_stop
        self.questions = 0

    async def run(
        self,
        effect: CallLLM,
        scope: RunScope,
        request: ModelRequest,
        complete: Callable[[], Awaitable[ModelResult]],
        ceiling: Callable[[ModelRequest], Decimal | None] | None,
        number: int,
    ) -> tuple[ModelResult, int]:
        while True:

            async def try_call() -> JsonValue:
                found = await self._round(effect, scope, request, complete, ceiling)
                return found.model_dump(mode="json")

            outcome = _Round.model_validate(
                await self.save(child_scope(scope, f"spend-check:{number}"), try_call)
            )
            if outcome.failure is not None:
                kind = "retryable" if outcome.failure == "retryable" else "permanent"
                raise model_failure(kind, outcome.message, outcome.charges)
            if outcome.check is None:
                return model_result(outcome.answer), number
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
        ceiling: Callable[[ModelRequest], Decimal | None] | None,
    ) -> _Round:
        try:
            return await self._call(effect, scope, request, complete, ceiling)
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
        ceiling: Callable[[ModelRequest], Decimal | None] | None,
    ) -> _Round:
        journal = self.journal
        calls = journal(scope, None) if journal is not None else []
        lost = Usage()
        for attempt, call in enumerate(calls, 1):
            if call.usage is None:
                call.usage = _lost_usage(effect, request, ceiling)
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
        reason = self.read_stop() if self.read_stop is not None else None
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
            physical.usage = _lost_usage(effect, request, ceiling)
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
                    f"Spend limit reached for {scope_name} this {period}: "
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


class SpendCallEffect(CallLLM):
    """A window-metered call without a K11 cap, carrying K11's price basis."""

    basis: Decimal | None = None


def _lost_usage(
    effect: CallLLM,
    request: ModelRequest,
    ceiling: Callable[[ModelRequest], Decimal | None] | None,
) -> Usage:
    upper = ceiling(request) if ceiling is not None else None
    if isinstance(effect, MeteredCall):
        return lost_charge(effect, 1, upper)[0]
    basis = effect.basis if isinstance(effect, SpendCallEffect) else None
    return Usage(cost_usd=upper if upper is not None else basis)
