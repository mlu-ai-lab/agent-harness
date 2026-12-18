"""Start keys (S5, #181, ADR 0120): one run per `Idempotency-Key` or webhook id.

A trigger fired twice must start one run. The start route, and the webhook
route with each delivery's `webhook-id`, claim a key for the caller's tenant
before they start anything: the first claim inserts the row, every later one
reads it. The claimant settles the row with its run's id once the run started,
or releases it when the start failed, so the next attempt starts afresh. A
claimant that died between its claim and its settle leaves a row with no run;
after a while another request takes it over (`take_over`).

A row holds a hash of the request, never its body, so a key reveals nothing a
retention job must delete. Rows carry their tenant (ADR 0105) and are kept, so a
key is honoured for at least the retention window (S9).
"""

from typing import Protocol

from pydantic import BaseModel


class StartKey(BaseModel):
    tenant_id: str
    key: str
    request: str  # sha256 of the request's canonical JSON
    thread_id: str  # where the run starts (a webhook's new thread)
    after: int  # the thread's last outbox sequence number when claimed
    run_id: str | None  # None until the claimant settles it
    claimed_at: float


class StartKeys(Protocol):
    def claim(
        self,
        tenant_id: str,
        key: str,
        *,
        request: str,
        thread_id: str,
        after: int,
        claimed_at: float,
    ) -> StartKey | None:
        """Claim the key: None when this call inserted it, else the row there."""
        raise NotImplementedError

    def get(self, tenant_id: str, key: str) -> StartKey | None:
        raise NotImplementedError

    def settle(self, tenant_id: str, key: str, run_id: str) -> None:
        """Record the run the key started; a key settled already keeps its run."""
        raise NotImplementedError

    def release(self, tenant_id: str, key: str, *, claimed_at: float) -> None:
        """Delete the claim made at `claimed_at`, if it is still unsettled."""
        raise NotImplementedError

    def take_over(
        self,
        tenant_id: str,
        key: str,
        *,
        stale_before: float,
        claimed_at: float,
        after: int,
    ) -> bool:
        """Claim an unsettled key whose claim is older than `stale_before` anew,
        at `claimed_at`; True when this call did."""
        raise NotImplementedError
