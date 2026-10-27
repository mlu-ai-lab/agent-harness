from collections.abc import Sequence

from kernel.effects import Effect, EffectResult
from kernel.ports import Runtime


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
    raise NotImplementedError
