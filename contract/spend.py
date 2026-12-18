"""Spend limits per user and per tenant, per UTC day and month (F8, #223, ADR 0113).

`SpendLimit` is one limit as configured on the Harness and the server. Spend is
counted in a `SpendStore`, which mirrors pydantic-ai-harness's batch spend store
(`BatchSpendStore`: every window of one call in one `add_many`, each entry with
a token so a re-run of the same step and attempt adds nothing twice); its plain
`SpendStore` is deprecated upstream and has no token (ADR 0117). Harness's
`PostgresSpendStore` and `InMemorySpendStore` are adapted in `ports/harness.py`;
`contract/sqlite.py` has the SQLite twin.

A window is named `<scope>:<window>` ("user:day", "tenant:month"); its store key
also holds the scope's id and the UTC period, as Harness's day and month keys do.
"""

from collections.abc import Mapping, Sequence
from contextvars import ContextVar
from decimal import Decimal
from typing import Annotated, Literal, Protocol

from pydantic import BaseModel, Field

type Dollars = Annotated[Decimal, Field(gt=0, allow_inf_nan=False)]

# An accrual has one tenant, including its allowance and deduplication rows.
# Keep that metadata out of the mirrored upstream batch store protocol.
spend_tenant: ContextVar[str | None] = ContextVar("spend_tenant", default=None)


class SpendLimit(BaseModel):
    scope: Literal["user", "tenant"]
    window: Literal["day", "month"]
    usd: Dollars
    ceiling: Dollars | None = None  # None: 2 x usd; always stops, never asks
    allow_usd: Dollars | None = None  # what "allow" adds; None: usd / 2
    overrides: dict[str, Dollars] = Field(default_factory=dict)  # id -> its own usd


class Spent(BaseModel):
    """What one window has counted (Harness's `Spent`)."""

    usd: Decimal = Decimal(0)
    tokens: int = 0
    requests: int = 0
    unpriced_requests: int = 0


class SpendEntry(BaseModel):
    """One window's share of one model call (Harness's `SpendEntry`)."""

    key: str
    usd: Decimal = Decimal(0)
    tokens: int = 0
    requests: int = 0
    unpriced: int = 0
    ttl_s: float | None = None  # how long the key may be kept; None: forever
    # The call this entry came from: an entry whose token the store has applied to
    # its key already adds nothing (a re-run of the same step and attempt).
    token: str | None = None


class SpendStore(Protocol):
    async def get_many(self, keys: Sequence[str]) -> Mapping[str, Spent]:
        """Each key's total; a key never written reads as zero."""
        raise NotImplementedError

    async def add_many(self, entries: Sequence[SpendEntry]) -> Mapping[str, Spent]:
        """Apply every entry in one transaction and return each key's new total."""
        raise NotImplementedError
