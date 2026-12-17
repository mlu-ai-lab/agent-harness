"""Auth (S3, #176, ADR 0083): company OIDC tokens and per-user API keys.

A request carries `Authorization: Bearer <OIDC token>` or `X-API-Key: <key>`
(LangGraph Agent Server's header). The verified user and tenant fill the run
context (K6); a request body never names them. An OIDC token is checked for its
signature against the issuer's JWKS (fetched again for a key id it doesn't know,
so a rotated key verifies), its issuer, audience and expiry, with a maintained
library (Authlib or PyJWT, pinned in #176). An API key is stored only as a hash
and stops working once revoked. Anything else is `Unauthorized`, a 401.
"""

from collections.abc import Mapping
from pathlib import Path
from typing import Literal, Protocol

from pydantic import BaseModel


class Unauthorized(Exception):
    """No credentials, or credentials that don't verify: a 401."""


class Caller(BaseModel):
    user_id: str
    tenant_id: str
    via: Literal["oidc", "api_key"]


class OIDCConfig(BaseModel):
    issuer: str
    audience: str
    jwks_url: str
    user_claim: str = "sub"
    tenant_claim: str = "tenant"
    leeway_s: float = 0


class OIDCVerifier:
    def __init__(self, config: OIDCConfig):
        self.config = config

    def verify(self, token: str) -> Caller:
        """The token's user and tenant; raises Unauthorized."""
        raise NotImplementedError("#176: OIDCVerifier.verify (S3)")


class APIKey(BaseModel):
    key_id: str
    user_id: str
    tenant_id: str
    created_at: float
    revoked_at: float | None = None


class APIKeyStore(Protocol):
    def create(self, user_id: str, tenant_id: str) -> tuple[APIKey, str]:
        """A new key for the user: its record and the secret, shown only now."""
        raise NotImplementedError

    def verify(self, secret: str) -> Caller | None:
        """The key's user and tenant; None for an unknown or revoked key."""
        raise NotImplementedError

    def revoke(self, key_id: str) -> None:
        raise NotImplementedError


def api_keys(database: Path | str) -> APIKeyStore:
    """The API key store in a SQLite file or a postgresql:// database."""
    raise NotImplementedError("#176: api_keys (S3)")


class Auth(Protocol):
    def authenticate(self, headers: Mapping[str, str]) -> Caller:
        """The caller a request's headers prove; raises Unauthorized."""
        raise NotImplementedError


class Authenticator(Auth):
    """OIDC bearer tokens, API keys, or both."""

    def __init__(
        self, *, oidc: OIDCVerifier | None = None, keys: APIKeyStore | None = None
    ):
        self.oidc, self.keys = oidc, keys

    def authenticate(self, headers: Mapping[str, str]) -> Caller:
        raise NotImplementedError("#176: Authenticator.authenticate (S3)")
