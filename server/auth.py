"""Auth (S3, #176, ADR 0083, ADR 0105): company OIDC tokens and per-user API keys.

A request carries `Authorization: Bearer <OIDC token>` or `X-API-Key: <key>`
(LangGraph Agent Server's header). The verified user and tenant fill the run
context (K6); a request body never names them. Anything else is `Unauthorized`,
a 401.

An OIDC token is verified with PyJWT (`jwt.PyJWKClient`, `jwt.decode`), never
our own JOSE code: its signature against the issuer's JWKS, with an allowed
asymmetric algorithm only, then its issuer, audience and expiry. The JWKS is
cached and fetched again for a key id it doesn't hold, so a rotated key
verifies; `jwks_cooldown_s` spaces those refetches.

An API key is `hk_` and 32 random bytes; only its SHA-256 digest is stored (the
key is random, so a slow hash adds nothing), and a revoked key stops working.
"""

import hashlib
import logging
import secrets
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Literal, Protocol, runtime_checkable

from pydantic import BaseModel

from contract.extras import extra_imports
from contract.tenancy import APIKey, APIKeyRows
from runtimes.wiring import Backend

if TYPE_CHECKING:
    from starlette.requests import Request

    from ports.postgres import Pool

with extra_imports("server"):
    import jwt

__all__ = [
    "APIKey",
    "APIKeyStore",
    "Auth",
    "Authenticator",
    "Caller",
    "OIDCConfig",
    "OIDCVerifier",
    "RequestAuth",
    "Unauthorized",
    "api_keys",
]

logger = logging.getLogger(__name__)

KEY_PREFIX = "hk_"


class Unauthorized(Exception):
    """No credentials, or credentials that don't verify: a 401."""


type DeploymentRole = Literal["runner", "admin"]
type RoleMapping = Callable[[str, str, Mapping[str, object]], DeploymentRole | None]


class Caller(BaseModel):
    user_id: str
    tenant_id: str
    via: Literal["oidc", "api_key", "webhook", "tailscale"]
    role: Literal["tenant_admin"] | None = None
    deployment_role: DeploymentRole | None = None


class OIDCConfig(BaseModel):
    issuer: str
    audience: str
    jwks_url: str
    user_claim: str = "sub"
    tenant_claim: str = "tenant"
    leeway_s: float = 0
    # Asymmetric only: a key's type must match its algorithm, so listing both
    # families lets no token pick a weaker check.
    algorithms: tuple[str, ...] = ("RS256", "ES256")
    jwks_cache_s: float = 300  # how long a fetched JWKS is used
    jwks_cooldown_s: float = 0  # least time between refetches for an unknown key id
    jwks_timeout_s: float = 10


class OIDCVerifier:
    def __init__(self, config: OIDCConfig, *, roles: RoleMapping | None = None):
        self.config = config
        self.roles = roles
        self.jwks = jwt.PyJWKClient(
            config.jwks_url,
            lifespan=config.jwks_cache_s,
            timeout=config.jwks_timeout_s,
            cooldown_duration=config.jwks_cooldown_s,
        )

    def verify(self, token: str) -> Caller:
        """The token's user, tenant and tenant admin role; raises Unauthorized."""
        config = self.config
        try:
            key = self.jwks.get_signing_key_from_jwt(token)
            claims = jwt.decode(
                token,
                key,
                algorithms=list(config.algorithms),
                audience=config.audience,
                issuer=config.issuer,
                leeway=config.leeway_s,
                options={"require": ["exp", "iss", "aud"]},
            )
        except jwt.PyJWTError as error:
            raise Unauthorized(f"token refused: {type(error).__name__}") from error
        user, tenant = claims.get(config.user_claim), claims.get(config.tenant_claim)
        if not isinstance(user, str) or not user:
            raise Unauthorized(f"token has no {config.user_claim!r}")
        if not isinstance(tenant, str) or not tenant:
            raise Unauthorized(f"token has no {config.tenant_claim!r}")
        role = "tenant_admin" if claims.get("role") == "tenant_admin" else None
        return Caller(
            user_id=user,
            tenant_id=tenant,
            via="oidc",
            role=role,
            deployment_role=None
            if self.roles is None
            else self.roles(user, tenant, claims),
        )


class APIKeyStore(Protocol):
    def create(self, user_id: str, tenant_id: str) -> tuple[APIKey, str]:
        """A new key for the user: its record and the secret, shown only now."""
        raise NotImplementedError

    def verify(self, secret: str) -> Caller | None:
        """The key's user and tenant; None for an unknown or revoked key."""
        raise NotImplementedError

    def revoke(self, key_id: str) -> None:
        raise NotImplementedError


def digest(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


class StoredAPIKeys(APIKeyStore):
    """API keys over a store of records and digests (`Backend.api_keys`)."""

    def __init__(self, rows: APIKeyRows):
        self.rows = rows

    def create(self, user_id: str, tenant_id: str) -> tuple[APIKey, str]:
        if not user_id or not tenant_id:
            raise ValueError("An API key needs a user and a tenant")
        secret = KEY_PREFIX + secrets.token_urlsafe(32)
        key = APIKey(
            key_id="key_" + secrets.token_hex(8),
            user_id=user_id,
            tenant_id=tenant_id,
            created_at=time.time(),
        )
        self.rows.add(key, digest(secret))
        return key, secret

    def verify(self, secret: str) -> Caller | None:
        if not secret.startswith(KEY_PREFIX):
            return None
        key = self.rows.find(digest(secret))
        if key is None or key.revoked_at is not None:
            return None
        return Caller(user_id=key.user_id, tenant_id=key.tenant_id, via="api_key")

    def revoke(self, key_id: str) -> None:
        self.rows.revoke(key_id, time.time())


def api_keys(database: Path | str, *, pool: Pool | None = None) -> APIKeyStore:
    """The API key store in a SQLite file or a postgresql:// database; `pool`:
    the server's shared Postgres pool (`Harness.pool`)."""
    return StoredAPIKeys(Backend(database, pool=pool).api_keys)


class Auth(Protocol):
    def authenticate(self, headers: Mapping[str, str]) -> Caller:
        """The caller a request's headers prove; raises Unauthorized."""
        raise NotImplementedError


@runtime_checkable
class RequestAuth(Protocol):
    def authenticate_request(self, request: Request) -> Caller:
        """Authenticate using request metadata as well as headers."""
        raise NotImplementedError


class Authenticator(Auth):
    """OIDC bearer tokens, API keys, or both. A request with an `Authorization`
    header is judged by it alone, so a bad token never falls back to a key."""

    def __init__(
        self, *, oidc: OIDCVerifier | None = None, keys: APIKeyStore | None = None
    ):
        self.oidc, self.keys = oidc, keys

    def authenticate(self, headers: Mapping[str, str]) -> Caller:
        lowered = {name.lower(): value for name, value in headers.items()}
        authorization, key = lowered.get("authorization"), lowered.get("x-api-key")
        if authorization is not None:
            scheme, _, token = authorization.strip().partition(" ")
            if scheme.lower() != "bearer" or not token.strip():
                raise Unauthorized("Authorization must be a Bearer token")
            if self.oidc is None:
                raise Unauthorized("bearer tokens aren't accepted here")
            return self.oidc.verify(token.strip())
        if key is not None and self.keys is not None:
            caller = self.keys.verify(key.strip())
            if caller is None:
                raise Unauthorized("unknown or revoked API key")
            return caller
        raise Unauthorized("no credentials")
