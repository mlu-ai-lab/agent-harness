import asyncio
import json
from collections.abc import Awaitable, Sequence

from kernel.charges import ChargedFailure
from kernel.control import ModelStopped
from kernel.effects import (
    AskHuman,
    CallLLM,
    CallTool,
    Done,
    Effect,
    EffectResult,
    RunAgent,
)
from kernel.ports import ModelResult, Runtime


class BrainError(Exception):
    pass


class UnknownEffect(BrainError):
    pass


class DuplicateEffectId(BrainError):
    pass


class DoneInBatch(BrainError):
    pass


class StateNotSerialisable(BrainError):
    pass


class EffectIdMismatch(BrainError):
    """A runtime answered an effect with another effect's result.

    A runtime bug, not a brain bug, but handled the same way: replaying won't fix
    it, so the run fails rather than fold a sibling's result in the wrong slot.
    """


def check_batch(effects: Sequence[Effect]) -> list[str]:
    """The batch's effect ids; brain bugs raise before any effect starts (invariant 4)."""
    seen: set[str] = set()
    effect_ids: list[str] = []
    for effect in effects:
        if isinstance(effect, Done):
            raise DoneInBatch("Done must be handled alone by the loop")
        if not isinstance(effect, (CallLLM, CallTool, RunAgent, AskHuman)):
            raise UnknownEffect(f"Unknown effect: {type(effect).__name__}")
        if effect.effect_id in seen:
            raise DuplicateEffectId(effect.effect_id)
        seen.add(effect.effect_id)
        effect_ids.append(effect.effect_id)
    return effect_ids


async def run_batch(effects: Sequence[Effect], rt: Runtime) -> list[EffectResult]:
    effect_ids = check_batch(effects)

    async def model_result(
        effect: CallLLM, pending: Awaitable[ModelResult]
    ) -> EffectResult:
        try:
            result = await pending
        except (ModelStopped, ChargedFailure) as error:
            stop = error.reason if isinstance(error, ModelStopped) else error.stop
            if stop is None:
                raise
            # The other effects in a mixed batch still settle, including
            # questions which need a denial and calls already in the ledger.
            return EffectResult(
                effect_id=effect.effect_id,
                error_kind="permanent",
                error=stop,
                value={"stop": stop},
            )
        return EffectResult(
            effect_id=effect.effect_id, value=result.model_dump(mode="json")
        )

    pending: list[Awaitable[EffectResult]] = []
    started: list[str] = []  # the effect id each pending awaitable was started for
    humans: list[AskHuman] = []
    registration_error = None
    try:
        for effect_id, effect in zip(effect_ids, effects, strict=True):
            match effect:
                case CallLLM():
                    pending.append(model_result(effect, rt.llm(effect)))
                case CallTool():
                    pending.append(rt.tool(effect))
                case RunAgent():
                    pending.append(rt.agent(effect))
                case AskHuman():
                    humans.append(effect)
                    continue
            started.append(effect_id)
    except BaseException as exc:
        registration_error = exc

    # Join even failed/paused siblings before allowing any exception to escape.
    outcomes = await asyncio.gather(*pending, return_exceptions=True)
    if registration_error is not None:
        raise registration_error
    failures = [outcome for outcome in outcomes if isinstance(outcome, BaseException)]
    # A sibling's pause still lets this batch's questions join the same pause (C2):
    # the runtime collects every open question before the pause propagates.
    if failures and not (humans and all(rt.is_control_flow(f) for f in failures)):
        raise failures[0]
    results = {
        effect_id: _checked(effect_id, outcome)
        for effect_id, outcome in zip(started, outcomes, strict=True)
        if not isinstance(outcome, BaseException)
    }
    if humans:
        # A sibling's pause was recorded by its own step; if the ask pauses too,
        # its pause is the one that carries this batch's questions to the host.
        answers = await rt.ask(humans)
        if failures:
            raise failures[0]
        # One call answers them all: join by id, but every id exactly once.
        asked = sorted(effect.effect_id for effect in humans)
        got = sorted(getattr(result, "effect_id", None) or "" for result in answers)
        if got != asked or not all(isinstance(r, EffectResult) for r in answers):
            raise EffectIdMismatch(f"Runtime answered {got} when asked {asked}")
        results.update((result.effect_id, result) for result in answers)
    try:
        ordered = [results[effect_id] for effect_id in effect_ids]
        for result in ordered:
            json.dumps(result.model_dump(mode="json"), allow_nan=False)
    except (KeyError, TypeError, ValueError) as exc:
        raise BrainError(
            "Runtime returned an invalid or non-JSON effect result"
        ) from exc
    return ordered


def _checked(effect_id: str, result: object) -> EffectResult:
    """Join by the effect each result was started for, never by what it claims."""
    if not isinstance(result, EffectResult):
        raise BrainError(f"Runtime returned {type(result).__name__} for {effect_id}")
    if result.effect_id != effect_id:
        raise EffectIdMismatch(
            f"Runtime answered {effect_id} with the result of {result.effect_id}"
        )
    return result
