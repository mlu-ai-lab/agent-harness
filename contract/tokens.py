"""Stored MCP OAuth credentials (S4, #103, ADR 0119): sealed blobs, one per server, user, tenant and kind.

A row holds only what `ports.mcp.MCPTokens` sealed with its tenant's key: the
store never sees a token or a client secret in plain text, and never decrypts.
`kind` is `tokens` (access and refresh tokens, and when they were set) or
`client` (the registered client's information).
"""

from contextlib import AbstractContextManager
from dataclasses import dataclass
from typing import Literal, Protocol, runtime_checkable

from contract.inbox import Query

type TokenKind = Literal["tokens", "client"]


class MCPTokenRows(Protocol):
    def get(
        self, *, server: str, user_id: str, tenant_id: str, kind: TokenKind
    ) -> bytes | None:
        raise NotImplementedError

    def put(
        self,
        *,
        server: str,
        user_id: str,
        tenant_id: str,
        kind: TokenKind,
        sealed: bytes,
    ) -> None:
        """Replace the row's blob (or make the row)."""
        raise NotImplementedError


@dataclass(frozen=True)
class PendingAuthorization:
    state: str
    server: str
    user_id: str
    tenant_id: str
    expires_at: float
    sealed: bytes


@runtime_checkable
class MCPPendingRows(Protocol):
    def save_pending(self, pending: PendingAuthorization) -> None:
        """Replace the previous flow for this server, user and tenant."""
        raise NotImplementedError

    def take_pending(
        self, state: str, *, user_id: str, tenant_id: str, now: float
    ) -> tuple[str, bytes] | None:
        """Consume a matching unexpired flow once and return its server and blob."""
        raise NotImplementedError

    def expire_pending(self, now: float) -> None:
        """Delete flows whose callback window has closed."""
        raise NotImplementedError


PENDING_AUTHORIZATIONS = (
    "CREATE TABLE IF NOT EXISTS mcp_pending_authorizations ("
    " state TEXT NOT NULL UNIQUE, server TEXT NOT NULL, user_id TEXT NOT NULL,"
    " tenant_id TEXT NOT NULL, expires_at {timestamp} NOT NULL, sealed {blob} NOT NULL,"
    " PRIMARY KEY (server, user_id, tenant_id))"
)
PENDING_EXPIRY = (
    "CREATE INDEX IF NOT EXISTS mcp_pending_expiry"
    " ON mcp_pending_authorizations (expires_at)"
)


class _PendingAuthorizationQueries:
    def _query(self, *, fenced: bool = False) -> AbstractContextManager[Query]:
        raise NotImplementedError

    def save_pending(self, pending: PendingAuthorization) -> None:
        with self._query() as query:
            query(
                "INSERT INTO mcp_pending_authorizations"
                " (state, server, user_id, tenant_id, expires_at, sealed)"
                " VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT (server, user_id, tenant_id)"
                " DO UPDATE SET state = excluded.state, expires_at = excluded.expires_at,"
                " sealed = excluded.sealed",
                (
                    pending.state,
                    pending.server,
                    pending.user_id,
                    pending.tenant_id,
                    pending.expires_at,
                    pending.sealed,
                ),
            )

    def take_pending(
        self, state: str, *, user_id: str, tenant_id: str, now: float
    ) -> tuple[str, bytes] | None:
        with self._query() as query:
            row = query(
                "DELETE FROM mcp_pending_authorizations WHERE state = ?"
                " AND user_id = ? AND tenant_id = ? AND expires_at > ?"
                " RETURNING server, sealed",
                (state, user_id, tenant_id, now),
            ).fetchone()
        return None if row is None else (row[0], bytes(row[1]))

    def expire_pending(self, now: float) -> None:
        with self._query() as query:
            query(
                "DELETE FROM mcp_pending_authorizations WHERE expires_at <= ?", (now,)
            )
