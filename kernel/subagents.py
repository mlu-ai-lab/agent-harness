"""Sub-agent semantics shared by the loop and every host (K4, ADR 0010).

Pure: the run-wide budget split, what a child's step charges its parent, and
how a child's `AgentResult` reaches the parent's `fold`.
"""

from collections.abc import Sequence

from kernel.effects import AgentResult, EffectResult, RunAgent, SideEffect


class Delegation(RunAgent):
    """A `RunAgent` the kernel's gate screened, carrying the child's budget share.

    Brains emit plain `RunAgent`; only the gate builds a `Delegation`, so a host
    runs a sub-agent only for a delegation the parent declared.
    """

    budget: int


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


def charge(result: EffectResult) -> int:
    """Steps a delegation's result charges the parent: the child's whole subtree."""
    value = result.value
    if isinstance(value, dict):
        steps = value.get("steps")
        if type(steps) is int and steps > 0:
            return steps
    return 0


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
