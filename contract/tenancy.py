"""Tenancy (S3, #176, ADR 0083): which tenant owns each thread, and API key rows.

A thread belongs to the tenant whose caller created it (`POST /threads`) or
first started a run on it; nobody else ever sees it. Every row a run writes
takes its tenant from its thread's owner in the same INSERT (`tenant_id`), so a
store never needs the run context to scope a row. A thread nobody owns (a run
started outside the server) writes rows with no tenant.

An API key is kept as its record and a digest of its secret, never the secret;
`server.auth` makes, hashes and checks secrets.
"""

from typing import Protocol

from pydantic import BaseModel


class ThreadOwners(Protocol):
    def claim(self, thread_id: str, *, tenant_id: str, user_id: str) -> str:
        """Make the thread `tenant_id`'s unless it already has an owner; returns
        the owning tenant, which differs from `tenant_id` when another has it."""
        raise NotImplementedError

    def owner(self, thread_id: str) -> str | None:
        """The tenant that owns the thread; None when nobody does."""
        raise NotImplementedError

    def user_owner(self, thread_id: str, *, tenant_id: str) -> str | None:
        """The thread's original user in this tenant, if one exists."""
        raise NotImplementedError


class APIKey(BaseModel):
    key_id: str
    user_id: str
    tenant_id: str
    created_at: float
    revoked_at: float | None = None


class APIKeyRows(Protocol):
    def add(self, key: APIKey, digest: str) -> None:
        raise NotImplementedError

    def find(self, digest: str) -> APIKey | None:
        """The key whose secret has this digest, revoked or not."""
        raise NotImplementedError

    def revoke(self, key_id: str, at: float) -> None:
        """Mark the key revoked at `at`; a key revoked already keeps its time."""
        raise NotImplementedError
