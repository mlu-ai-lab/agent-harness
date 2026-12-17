"""The memory block (F3, ADR 0074): the tools `remember` and `recall` over a
`MemoryProvider`. Writes go through the ledger; built-in reads are pinned per run,
an external provider's reads are saved steps.
"""

from typing import Literal

from contract.memory import MemoryProvider
from kernel.pipeline import Stage


class MemoryExtension:
    stage = Stage.TOOL
    provides = frozenset({"memory"})

    def __init__(
        self,
        provider: MemoryProvider,
        *,
        scope: Literal["user", "tenant", "agent"] | None = None,  # None: the run's
    ):
        raise NotImplementedError("#164: MemoryExtension (F3)")
