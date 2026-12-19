"""F8's UTC window and allowance policy, over the batch spend store."""

import json
import time
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from decimal import Decimal

from contract.leases import Clock
from contract.spend import (
    SpendCheck,
    SpendEntry,
    SpendLimit,
    SpendStore,
    Spent,
    WindowCheck,
    spend_at,
    spend_tenant,
)
from kernel.agent import FailClosed
from kernel.context import RunContext
from kernel.effects import Usage
from kernel.ids import RunScope, idempotency_key


def _actor(scope: str, context: RunContext) -> str | None:
    return context.user_id if scope == "user" else context.tenant_id


def _key(window: str, context: RunContext, at: float) -> str:
    scope, period = window.split(":")
    date = datetime.fromtimestamp(at, UTC)
    bucket = date.date().isoformat() if period == "day" else date.strftime("%Y-%m")
    # A user can have the same subject string in two separate tenants.
    tenant = context.tenant_id if scope == "user" else None
    return json.dumps(
        [window, tenant, _actor(scope, context), bucket], separators=(",", ":")
    )


class SpendLimits:
    def __init__(
        self,
        limits: Sequence[SpendLimit],
        store: SpendStore,
        *,
        clock: Clock = time.time,
    ):
        self.limits = {f"{limit.scope}:{limit.window}": limit for limit in limits}
        if len(self.limits) != len(limits):
            raise ValueError("Duplicate spend limit for a scope and window")
        self.store, self.clock = store, clock

    def validate_context(self, context: RunContext) -> None:
        for limit in self.limits.values():
            if not _actor(limit.scope, context):
                raise FailClosed(f"Spend limits require a {limit.scope}_id")

    async def check(self, scope: RunScope, context: RunContext) -> SpendCheck:
        self.validate_context(context)
        now = self.clock()
        keys = {window: _key(window, context, now) for window in self.limits}
        totals = await self.store.get_many(
            [key for base in keys.values() for key in (base, "allow:" + base)]
        )
        ask = None
        for window, key in keys.items():
            limit = self.limits[window]
            actor = _actor(limit.scope, context)
            assert actor is not None
            base = limit.overrides.get(actor, limit.usd)
            ceiling = limit.ceiling if limit.ceiling is not None else base * 2
            spent = totals[key].usd
            effective = min(base + totals["allow:" + key].usd, ceiling)
            if spent >= ceiling or totals[key].unpriced_requests:
                return WindowCheck(verdict="stop", at=now)
            if spent >= effective and ask is None:
                allowance = limit.allow_usd if limit.allow_usd is not None else base / 2
                ask = WindowCheck(
                    verdict="ask",
                    spent_usd=spent,
                    limit_usd=effective,
                    allow_usd=min(allowance, ceiling - effective),
                    window=window,
                    at=now,
                )
        return ask or WindowCheck(verdict="ok", at=now)

    async def charge(
        self, scope: RunScope, context: RunContext, cost: Usage, *, attempt: int
    ) -> None:
        at = spend_at.get()
        token = f"{idempotency_key(scope)}:{attempt}"
        now = (
            await self._origin(context, f"call:{token}", self.clock())
            if at is None
            else at
        )
        # Track both periods and both available actors even if policy currently
        # checks a subset. Enabling another limit can use the spend already known.
        entries = [
            SpendEntry(
                key=_key(f"{actor}:{period}", context, now),
                token=token,
                usd=cost.cost_usd or Decimal(0),
                tokens=cost.input + cost.output,
                requests=1,
                unpriced=int(cost.cost_usd is None),
            )
            for actor in ("user", "tenant")
            if _actor(actor, context)
            for period in ("day", "month")
        ]
        await self._add(context, entries)

    async def allow(
        self, question_id: str, context: RunContext, window: str, usd: Decimal
    ) -> None:
        at = spend_at.get()
        origin = json.dumps([window, context.tenant_id, context.user_id, question_id])
        now = await self._origin(
            context, f"question:{origin}", self.clock() if at is None else at
        )
        await self._add(
            context,
            [
                SpendEntry(
                    key="allow:" + _key(window, context, now),
                    token=question_id,
                    usd=usd,
                )
            ],
        )

    async def _origin(self, context: RunContext, token: str, at: float) -> float:
        # The public guard also accepts retries without a saved check. Bind
        # those writes to their first period, even when the retry crosses UTC.
        key = "spend-origin:" + token
        found = await self._add(
            context, [SpendEntry(key=key, tokens=int(at), token="first")]
        )
        return float(found[key].tokens)

    async def _add(
        self, context: RunContext, entries: Sequence[SpendEntry]
    ) -> Mapping[str, Spent]:
        tenant = spend_tenant.set(context.tenant_id)
        try:
            return await self.store.add_many(entries)
        finally:
            spend_tenant.reset(tenant)

    async def spent(self, context: RunContext, window: str) -> Decimal:
        key = _key(window, context, self.clock())
        return (await self.store.get_many([key]))[key].usd
