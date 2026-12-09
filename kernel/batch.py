import asyncio
import json
from collections.abc import Awaitable, Sequence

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


async def run_batch(effects: Sequence[Effect], rt: Runtime) -> list[EffectResult]:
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

    async def model_result(
        effect: CallLLM, pending: Awaitable[ModelResult]
    ) -> EffectResult:
        result = await pending
        return EffectResult(
            effect_id=effect.effect_id, value=result.model_dump(mode="json")
        )

    pending: list[Awaitable[EffectResult]] = []
    humans: list[AskHuman] = []
    registration_error = None
    try:
        for effect in effects:
            match effect:
                case CallLLM():
                    pending.append(model_result(effect, rt.llm(effect)))
                case CallTool():
                    pending.append(rt.tool(effect))
                case RunAgent():
                    pending.append(rt.agent(effect))
                case AskHuman():
                    humans.append(effect)
    except BaseException as exc:
        registration_error = exc

    # Join even failed/paused siblings before allowing any exception to escape.
    outcomes = await asyncio.gather(*pending, return_exceptions=True)
    if registration_error is not None:
        raise registration_error
    results: dict[str, EffectResult] = {}
    for outcome in outcomes:
        if isinstance(outcome, BaseException):
            raise outcome
        results[outcome.effect_id] = outcome
    if humans:
        for result in await rt.ask(humans):
            results[result.effect_id] = result
    try:
        ordered = [results[effect_id] for effect_id in effect_ids]
        for result in ordered:
            json.dumps(result.model_dump(mode="json"), allow_nan=False)
    except (KeyError, TypeError, ValueError) as exc:
        raise BrainError(
            "Runtime returned an invalid or non-JSON effect result"
        ) from exc
    return ordered
