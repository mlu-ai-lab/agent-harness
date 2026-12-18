"""What a capped model step is charged for the calls kills cost it (K11, ADR 0062).

A kill while a model call is in flight loses its result, but the provider may
have billed it. A durable host marks each capped model call before it starts
(`kernel/steps.py` `ModelStep`), so a step that runs again knows how many of
its calls were lost. Each lost call is charged before the step calls again:
at the ceiling of its request when the model port gives
one, else at the basis; a charge that spends what the call may draw on stops
the agent instead. Pure: the types that carry a charge through a host's save, a
recording and the gate, and the rule that computes it.
"""

from decimal import Decimal
from typing import Literal

from pydantic import JsonValue

from kernel.control import ModelStopped, StopReason
from kernel.effects import CallLLM, ModelFailure, Usage
from kernel.ports import ModelResult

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


class ChargedResult(ModelResult):
    """A model step's answer after calls it lost to kills: `usage` is the call
    that answered, `lost` the charge for the lost ones."""

    lost: Usage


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

    def saved(self) -> dict[str, JsonValue]:
        """The charge as JSON, beside the failure's kind and message."""
        value: dict[str, JsonValue] = {
            "lost": self.lost.model_dump(mode="json"),
            "spent": self.spent,
        }
        if self.spend_stopped:
            value["spend_stopped"] = True
        if self.stop is not None:
            value["stop"] = self.stop
        return value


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
        return failure.saved()
    if isinstance(failure, ModelStopped):
        return {"stop": failure.reason}
    return None


def step_cost(result: ModelResult) -> Usage:
    """What a model step cost: its answer, and the calls it lost if any."""
    if isinstance(result, ChargedResult):
        return result.usage + result.lost
    return result.usage
