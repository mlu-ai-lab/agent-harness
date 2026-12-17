"""Retention (S9, #128, ADR 0089): a window per tenant and a stub per run.

The retention job deletes the contents of every run that ended more than its
tenant's window ago (30 days by default) from every store, call marks included,
and keeps a `RetentionStub`: the run's ledger keys, so a retried key still never
runs its side effect again (invariant 6), and its cost total. The run's audit
lines stay in the audit table. Paused runs haven't ended, so they are kept.
Running the job twice changes nothing.
"""

from collections.abc import Mapping
from typing import Protocol

from pydantic import BaseModel


class RetentionStub(BaseModel):
    thread_id: str
    run_id: str
    tenant_id: str | None
    ledger_keys: list[str]
    cost_usd: float | None
    ended_at: float
    # The run's audit lines stay in the audit table.


class RetentionStore(Protocol):
    """Where the job keeps its stubs (SQLiteRetentionStore, PostgresRetentionStore)."""

    def put(self, stub: RetentionStub) -> None:
        """Idempotent per (thread, run)."""
        raise NotImplementedError

    def get(self, thread_id: str, run_id: str) -> RetentionStub | None:
        raise NotImplementedError


def retain(
    stores: object,
    *,
    now: float,
    windows: Mapping[str, float],  # tenant id -> window in days
    default_days: float = 30,
) -> int:
    """Delete the contents of every run that ended more than its tenant's window
    before `now`, keeping a stub per run; returns the runs deleted. Idempotent."""
    raise NotImplementedError("#128: retain (S9)")
