"""Physical model accounting and the saved outcome format (K11)."""

from collections.abc import Awaitable, Callable
from decimal import Decimal
from typing import Protocol, runtime_checkable

from pydantic import BaseModel, JsonValue

from contract.runs import CallMarks
from kernel.agent import FailClosed
from kernel.control import ModelStopped, ReadStop, StopReason
from kernel.effects import CallLLM, ModelFailure, Usage
from kernel.ids import RunScope
from kernel.ports import (
    COST_SPENT,
    ChargedFailure,
    FailureKind,
    MeteredCall,
    ModelRequest,
    ModelResult,
    SpendCallEffect,
)


class ChargedResult(ModelResult):
    """A model step's answer after calls it lost to kills: `usage` is the call
    that answered, `lost` the charge for the lost ones."""

    lost: Usage

    @property
    def total_usage(self) -> Usage:
        return self.usage + self.lost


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


type SaveOutcome = Callable[
    [RunScope, Callable[[], Awaitable[JsonValue]]], Awaitable[JsonValue]
]
"""A host saves a step's outcome and returns it on replay without running it again."""


def lost_charge(
    effect: MeteredCall, lost: int, ceiling: Decimal | None = None
) -> tuple[Usage, bool]:
    """What `lost` calls of a step are charged, and whether that spends what
    the step may draw on, so it must not call the model again.

    A lost call is the step's own request, sent again, so its `ceiling`, the
    most that request can cost, bounds it: each lost call is charged that
    (ADR 0078). With no ceiling each is charged at the basis, an estimate; with
    neither there is nothing to charge from, so the cap can't be enforced: the
    charge is everything left, and the step fails closed (ADR 0062).
    """
    each = effect.basis if ceiling is None else ceiling
    if each is None:
        return Usage(cost_usd=max(effect.left, Decimal(0))), True
    cost = each * lost
    return Usage(cost_usd=cost), cost >= effect.left


def model_result(value: JsonValue) -> ModelResult:
    """A model step's saved or recorded answer, with its charge if it has one."""
    if isinstance(value, dict) and "lost" in value:
        return ChargedResult.model_validate(value)
    return ModelResult.model_validate(value)


def model_failure(kind: FailureKind, message: str, saved: JsonValue) -> ModelFailure:
    """A model step's saved or recorded failure, with its charge if it has one."""
    stop = saved.get("stop") if isinstance(saved, dict) else None
    reason = (
        stop if isinstance(stop, str) and stop in ("cancelled", "timeout") else None
    )
    if isinstance(saved, dict) and isinstance(saved.get("lost"), dict):
        lost = Usage.model_validate(saved["lost"])
        return ChargedFailure(
            kind,
            message,
            lost,
            spent=saved.get("spent") is True,
            spend_stopped=saved.get("spend_stopped") is True,
            stop=reason,
        )
    return ModelStopped(reason) if reason is not None else ModelFailure(kind, message)


def failure_data(failure: ModelFailure) -> dict[str, JsonValue] | None:
    if isinstance(failure, ChargedFailure):
        value: dict[str, JsonValue] = {
            "lost": failure.lost.model_dump(mode="json"),
            "spent": failure.spent,
        }
        if failure.spend_stopped:
            value["spend_stopped"] = True
        if failure.stop is not None:
            value["stop"] = failure.stop
        return value
    if isinstance(failure, ModelStopped):
        return {"stop": failure.reason}
    return None


class _StoppedModel(BaseModel):
    """A dropped call's durable outcome, saved before its observer sees it."""

    stopped: StopReason
    lost: Usage | None = None


def _model_outcome(value: JsonValue) -> ModelResult | _StoppedModel:
    if isinstance(value, dict) and "stopped" in value:
        return _StoppedModel.model_validate(value)
    return model_result(value)


def saved_model_failure(failure: ModelFailure) -> dict[str, JsonValue]:
    return {
        "failure": failure.kind,
        "message": str(failure),
        **(failure_data(failure) or {}),
    }


def saved_model_result(value: JsonValue) -> ModelResult:
    if isinstance(value, dict) and "failure" in value:
        kind = "retryable" if value["failure"] == "retryable" else "permanent"
        message = value["message"]
        assert isinstance(message, str)
        raise model_failure(kind, message, value)
    return model_result(value)


class ModelSettlement:
    """Recover a kept outcome or account for physical calls inside its save."""

    failure_data = staticmethod(failure_data)
    model_failure = staticmethod(model_failure)
    model_result = staticmethod(model_result)

    def __init__(
        self,
        *,
        marks: CallMarks | None = None,
        save: SaveOutcome | None = None,
        ceiling: Callable[[ModelRequest], Decimal | None] | None = None,
        read_stop: ReadStop | None = None,
        durable: bool = False,
        replaying: bool = False,
    ):
        self.marks, self.save, self.ceiling = marks, save, ceiling
        self.read_stop, self.durable, self.replaying = read_stop, durable, replaying

    def next_attempt(self, effect: CallLLM, scope: RunScope, attempt: int) -> int:
        if isinstance(effect, MeteredCall) and self.marks is not None:
            # A host without an AttemptStore still records distinct physical calls.
            return max(attempt, self.marks.count(scope) + 1)
        return attempt

    def lost_usage(self, effect: CallLLM, request: ModelRequest) -> Usage:
        upper = self.ceiling(request) if self.ceiling is not None else None
        if isinstance(effect, MeteredCall):
            return lost_charge(effect, 1, upper)[0]
        basis = effect.basis if isinstance(effect, SpendCallEffect) else None
        return Usage(cost_usd=upper if upper is not None else basis)

    async def answer(
        self,
        effect: CallLLM,
        scope: RunScope,
        request: ModelRequest,
        prepare: PrepareModelCall,
    ) -> ModelResult:
        async def first() -> ModelResult | _StoppedModel:
            if isinstance(effect, MeteredCall) and self.durable and self.marks is None:
                raise FailClosed(
                    "A capped durable model call needs physical accounting"
                )
            return await self._call(effect, scope, request, prepare)

        async def saved() -> JsonValue:
            return (await first()).model_dump(mode="json")

        outcome = (
            await first()
            if self.save is None
            else _model_outcome(await self.save(scope, saved))
        )
        if isinstance(outcome, _StoppedModel):
            if outcome.lost is None:
                raise ModelStopped(outcome.stopped)
            raise ChargedFailure(
                "permanent", outcome.stopped, outcome.lost, stop=outcome.stopped
            )
        return outcome

    async def _call(
        self,
        effect: CallLLM,
        scope: RunScope,
        request: ModelRequest,
        prepare: PrepareModelCall,
    ) -> ModelResult | _StoppedModel:
        metered = effect if isinstance(effect, MeteredCall) else None
        marks = self.marks if metered is not None else None
        lost = marks.count(scope) if marks is not None else 0

        def charge(calls: int) -> tuple[Usage, bool]:
            if metered is None or not calls:
                return Usage(), False
            ceiling = self.ceiling(request) if self.ceiling is not None else None
            return lost_charge(metered, calls, ceiling)

        reason = self.read_stop() if self.read_stop is not None else None
        if reason is not None:
            return _StoppedModel(stopped=reason, lost=charge(lost)[0] if lost else None)
        usage, spent = charge(lost)
        if spent:
            raise ChargedFailure("permanent", COST_SPENT, usage, spent=True)

        send = prepare()
        try:
            if marks is not None:
                marks.mark(scope)
            result = await send()
        except ModelStopped as failure:
            if self.replaying:
                raise
            dropped = charge(lost + 1)[0] if metered is not None else None
            return _StoppedModel(stopped=failure.reason, lost=dropped)
        except ModelFailure as failure:
            if not lost:
                raise
            raise ChargedFailure(failure.kind, str(failure), usage) from failure
        return ChargedResult(**dict(result), lost=usage) if lost else result
