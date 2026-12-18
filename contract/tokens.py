"""Stored MCP OAuth credentials (S4, #103, ADR 0119): sealed blobs, one per server, user, tenant and kind.

A row holds only what `ports.mcp.MCPTokens` sealed with its tenant's key: the
store never sees a token or a client secret in plain text, and never decrypts.
`kind` is `tokens` (access and refresh tokens, and when they were set) or
`client` (the registered client's information).
"""

from typing import Literal, Protocol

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
