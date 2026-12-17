"""Sub-agent semantics shared by the loop and every host (K4, ADR 0010).

Pure: the run-wide budget split, the cost cap's split (K11, ADR 0040), what a
child's step charges its parent, how a child's `AgentResult` reaches the
parent's `fold`, and the spend tally a paused run reports (ADR 0065).
"""

from collections.abc import Sequence
from decimal import ROUND_FLOOR, Decimal, localcontext

from kernel.effects import AgentResult, EffectResult, RunAgent, SideEffect, Usage


class Delegation(RunAgent):
    """A `RunAgent` the kernel's gate screened, carrying the child's budget shares.

    Brains emit plain `RunAgent`; only the gate builds a `Delegation`, so a host
    runs a sub-agent only for a delegation the parent declared. `cost` is the
    most the child may spend on model calls; None when the run has no cap.
    `basis` is the most one of the parent's saved model calls cost: what the
    child charges a lost call until it has saved one of its own (ADR 0062).
    """

    budget: int
    cost: Decimal | None = None
    basis: Decimal | None = None


def shares(effect_ids: Sequence[str], remaining: int) -> dict[str, int]:
    """Split `remaining` steps among a batch's delegations, in listed order.

    Even shares; the remainder goes to the earliest listed. Depends only on the
    effects and their order, never on timing, and the shares sum to `remaining`.
    """
    if not effect_ids:
        return {}
    base, extra = divmod(max(0, remaining), len(effect_ids))
    return {
        effect_id: base + (1 if index < extra else 0)
        for index, effect_id in enumerate(effect_ids)
    }


def left(cap: Decimal | None, spent: Usage) -> Decimal | None:
    """What `cap` leaves after `spent`, which may be below 0; None without a cap.

    The cost is never unknown here: a capped agent fails on the first call with
    no price (ADR 0040). Rounds down, so it never grants more than is left.
    """
    if cap is None:
        return None
    with localcontext(rounding=ROUND_FLOOR):
        return cap - (spent.cost_usd or Decimal(0))


def cost_shares(
    effect_ids: Sequence[str], remaining: Decimal | None
) -> dict[str, Decimal | None]:
    """Split `remaining` dollars among a batch's delegations, in listed order.

    Equal shares, each rounded down; what rounding leaves stays with the parent.
    Unlike steps, no remainder goes to the earliest listed: a remainder computed
    from a rounded product can round up past `remaining`. The shares never sum
    above `remaining`, and depend only on the effects, their order and
    `remaining` (summed from saved results), never on timing.
    """
    if remaining is None:
        return dict.fromkeys(effect_ids)
    if not effect_ids:
        return {}
    with localcontext(rounding=ROUND_FLOOR):
        share = max(Decimal(0), remaining) / len(effect_ids)
    return dict.fromkeys(effect_ids, share)


def charge(result: EffectResult) -> int:
    """Steps a delegation's result charges the parent: the child's whole subtree."""
    value = result.value
    if isinstance(value, dict):
        steps = value.get("steps")
        if type(steps) is int and steps > 0:
            return steps
    return 0


def spend(result: EffectResult) -> Usage:
    """What a delegation's result spent: the child's whole subtree's usage."""
    value = result.value
    if isinstance(value, dict) and isinstance(value.get("usage"), dict):
        return Usage.model_validate(value["usage"])
    return Usage()


class Tally:
    """What one execution of a run has spent so far: `Paused.usage` (ADR 0065).

    Every agent's gate adds the cost of each result it records, under the
    result's effect path: a model step's, a charged failure's lost calls, and a
    finished sub-agent's `AgentResult.usage`, which replaces what the child's own
    gate added below its path, so no call counts twice. The sum is what
    `AgentResult.usage` sums, from the same results. Kept in memory for one
    execution and never saved: a resume replays the run and re-counts each
    saved result from zero, under the same paths.
    """

    def __init__(self) -> None:
        self._spent: dict[tuple[str, ...], Usage] = {}

    def add(self, path: tuple[str, ...], usage: Usage) -> None:
        below = [
            p for p in self._spent if len(p) > len(path) and p[: len(path)] == path
        ]
        for counted in below:
            del self._spent[counted]
        self._spent[path] = usage

    @property
    def usage(self) -> Usage:
        return sum((self._spent[p] for p in sorted(self._spent)), Usage())


def merge(lists: Sequence[Sequence[SideEffect]]) -> list[SideEffect]:
    """One entry per path, ordered by path; if sources disagree, unknown wins."""
    merged: dict[tuple[str, ...], SideEffect] = {}
    for side_effects in lists:
        for side in side_effects:
            if merged.get(side.path, side).status == "unknown_outcome":
                side = side.model_copy(update={"status": "unknown_outcome"})
            merged[side.path] = side
    return [merged[path] for path in sorted(merged)]


def outcome(
    effect_id: str, result: AgentResult, side_effects: Sequence[SideEffect]
) -> EffectResult:
    """The child's `AgentResult` as the parent's `RunAgent` result.

    `done` is ok. `stopped` and `failed` are `permanent`, carrying the partial
    answer and the side effects that ran or are `unknown_outcome`, so the parent
    doesn't blindly re-delegate an irreversible action.
    """
    if result.status == "done":
        return EffectResult(effect_id=effect_id, value=result.model_dump(mode="json"))
    listed = result.model_copy(update={"side_effects": list(side_effects)})
    return EffectResult(
        effect_id=effect_id,
        value=listed.model_dump(mode="json"),
        error_kind="permanent",
        error=f"sub-agent {result.status}: {result.error or 'no reason given'}"
        f" ({len(side_effects)} side effects ran or are unknown)",
    )
