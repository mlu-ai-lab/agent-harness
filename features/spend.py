"""Spend limits as the kernel's `SpendGuard` (F8, #223, ADR 0113).

`SpendLimits(limits, store)` counts each model call's cost in every matching
window of `store`, keyed by the run context's user and tenant ids and the UTC
day or month by `clock`. `check` says "ask" once a window reaches its limit
plus any allowance given, and "stop" at its ceiling (2x the limit by default);
`allow` records an allowance once per question id. A limit whose scope id the
run context lacks fails closed at the run's start. `Harness(spend=[...])` builds
it on the stores' database (`Backend.spend`).
"""

import time
from collections.abc import Sequence
from decimal import Decimal

from contract.leases import Clock
from contract.spend import SpendLimit, SpendStore
from kernel.context import RunContext
from kernel.ids import RunScope
from kernel.ports import SpendCheck, Usage


class SpendLimits:
    def __init__(
        self,
        limits: Sequence[SpendLimit],
        store: SpendStore,
        *,
        clock: Clock = time.time,  # what the windows read "now" from (fake_clock)
    ):
        raise NotImplementedError("#223: SpendLimits (F8)")

    async def check(self, scope: RunScope, context: RunContext) -> SpendCheck:
        raise NotImplementedError("#223: SpendLimits.check (F8)")

    async def charge(
        self, scope: RunScope, context: RunContext, cost: Usage, *, attempt: int
    ) -> None:
        raise NotImplementedError("#223: SpendLimits.charge (F8)")

    async def allow(
        self, question_id: str, context: RunContext, window: str, usd: Decimal
    ) -> None:
        raise NotImplementedError("#223: SpendLimits.allow (F8)")

    async def spent(self, context: RunContext, window: str) -> Decimal:
        """What the context's current `window` ("user:day", "tenant:month", ...)
        has counted, by `clock`; 0 for a window never written (ADR 0117)."""
        raise NotImplementedError("#223: SpendLimits.spent (F8)")
