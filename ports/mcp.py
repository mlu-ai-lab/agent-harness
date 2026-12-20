"""MCP tools (P3, ADR 0048): the one module that imports mcp.

Every MCP tool is a non-idempotent `write` unless its `MCPToolConfig` says
otherwise; server annotations never change a `ToolSpec` (invariant 12). Each
run pins its servers' tool lists in its pin step and connects with secrets
resolved for its own run context.

MCP OAuth (S4, ADR 0083, ADR 0119): a server with `oauth: true` is reached
through the mcp SDK's `OAuthClientProvider`, over the run's user and tenant's
`MCPTokens`, sealed with AES-GCM under the tenant's `TOKEN_KEY` (resolved for
`tenant:<id>` at the moment of use, like any secret). The SDK refreshes an
expired token through that storage. A run never starts an authorization: with
no usable token the connection is `CredentialMissing`, and a user connects a
server through `MCPTools.authorize` and `MCPTools.complete` (the server's
`/mcp/...` routes).
"""

import asyncio
import base64
import json
import logging
import os
import secrets as random
import time
from collections.abc import AsyncGenerator, Sequence
from contextlib import asynccontextmanager
from functools import cached_property
from pathlib import Path
from typing import Literal
from urllib.parse import urlencode, urljoin, urlsplit

from pydantic import (
    AnyUrl,
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    SecretStr,
    ValidationError,
)

from contract.extras import MissingExtra
from contract.messages import DocumentPart, ImagePart, TextPart
from contract.sqlite import SQLiteMCPTokenRows
from contract.tokens import (
    MCPPendingRows,
    MCPTokenRows,
    PendingAuthorization,
    TokenKind,
)
from kernel.context import (
    CredentialMissing,
    CredentialResolver,
    CredentialsHandle,
    RunContext,
    lookup,
)
from kernel.effects import ToolCall, ToolFailure, ToolSpec
from kernel.ids import RunScope
from kernel.ports import ToolContext, ToolPort

# An empty registry is part of Harness even when no MCP servers are configured.
try:
    from cryptography.exceptions import InvalidTag
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from mcp import ClientSession, StdioServerParameters, stdio_client, types
    from mcp.client.auth import (
        AuthorizationCodeResult,
        OAuthClientProvider,
        PKCEParameters,
    )
    from mcp.client.auth.utils import validate_authorization_response_iss
    from mcp.client.streamable_http import (
        create_mcp_http_client,
        streamable_http_client,
    )
    from mcp.shared._httpx_utils import next_request_within_origin
    from mcp.shared.auth import (
        OAuthClientInformationFull,
        OAuthClientMetadata,
        OAuthMetadata,
        OAuthToken,
        ProtectedResourceMetadata,
    )
except ModuleNotFoundError as error:
    _mcp_import_error = error
else:
    _mcp_import_error = None


def _require_mcp() -> None:
    if _mcp_import_error is not None:
        raise MissingExtra("mcp") from _mcp_import_error


CONNECT_TIMEOUT = 10
REQUEST_TIMEOUT = 30
_HINTS = {"readOnlyHint", "destructiveHint", "idempotentHint", "openWorldHint"}
logger = logging.getLogger(__name__)


class MCPToolConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    risk: Literal["read", "write", "irreversible"] = "write"
    idempotent: bool = False
    approval: bool = False


class MCPServer(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    transport: Literal["stdio", "streamable_http"]
    command: list[str] = Field(default_factory=list)  # stdio
    url: str | None = None  # streamable_http
    # HTTP header or stdio environment variable -> secret name, resolved per run
    credentials: dict[str, str] = Field(default_factory=dict)
    # an unlisted tool gets MCPToolConfig()'s defaults
    tools: dict[str, MCPToolConfig] = Field(default_factory=dict)
    safe_tools: frozenset[str] = Field(default_factory=frozenset)
    # streamable_http with OAuth (S4, #103): the mcp SDK's OAuthClientProvider over
    # the run's user and tenant's MCPTokens, encrypted with the tenant's TOKEN_KEY
    oauth: bool = False


# The secret, resolved for the handle `tenant:<tenant_id>`, that encrypts that
# tenant's MCP OAuth tokens (S4): a key in Fernet's format (urlsafe base64 of 32
# bytes), used as an AES-256-GCM key.
TOKEN_KEY = "MCP_TOKEN_KEY"
# How long a started authorization waits for its callback (MCPTools.authorize).
AUTHORIZE_TTL = 600


class UnknownAuthorization(LookupError):
    """No authorization in progress with this state for this user and tenant."""


class AuthorizationFailed(Exception):
    """The authorization server refused the code, or the server stayed closed."""


class MCPTools(ToolPort):
    """Calls the servers' tools; the pin step pins each server's tool list.

    Connections are per run and take their secrets from `credentials` for the
    run's context, inside the step (K6). A result is a list of message parts as
    JSON (ADR 0053).
    """

    def __init__(
        self,
        servers: Sequence[MCPServer],
        credentials: CredentialResolver,
        *,
        # The database MCPTokens live in (S4): a SQLite file, a postgresql:// URL,
        # or a store (`Backend.mcp_tokens`, on the harness's pool).
        tokens: Path | str | MCPTokenRows | None = None,
        # Where the authorization server sends the user back (`authorize`).
        redirect_uri: str | None = None,
        require_write_approval: bool = False,
    ):
        if servers:
            _require_mcp()
        for server in servers:
            if server.oauth and server.transport != "streamable_http":
                raise ValueError(f"MCP server {server.name!r}: OAuth needs HTTP")
        if tokens is None and any(server.oauth for server in servers):
            raise ValueError("MCP servers with OAuth need a token database")
        self.tokens, self.redirect_uri = tokens, redirect_uri
        self.require_write_approval = require_write_approval
        self.servers: dict[str, MCPServer] = {}
        for server in servers:
            if server.name in self.servers:
                raise ValueError(f"MCP server {server.name!r} is registered twice")
            if server.transport == "stdio" and not server.command:
                raise ValueError(f"MCP server {server.name!r} needs a command")
            if server.transport == "streamable_http" and not server.url:
                raise ValueError(f"MCP server {server.name!r} needs a URL")
            self.servers[server.name] = server.model_copy(deep=True)
        self.credentials = credentials

    async def pin(self, server: str, context: RunContext) -> list[ToolSpec]:
        """`server`'s tools now, its config applied: what `Pins.mcp` holds."""
        return [spec for spec, _ in await self.describe(server, context)]

    async def describe(
        self, name: str, context: RunContext
    ) -> list[tuple[ToolSpec, dict[str, JsonValue]]]:
        server = self.servers[name]
        secrets = await self._secrets(server, context)
        auth = await self._auth(server, context)
        tools: list[types.Tool] = []
        try:
            async with self._session(server, secrets, auth) as session:
                cursor = None
                seen: set[str] = set()
                async with asyncio.timeout(REQUEST_TIMEOUT):
                    while True:
                        page = await session.list_tools(
                            params=types.PaginatedRequestParams(cursor=cursor)
                        )
                        tools.extend(page.tools)
                        cursor = page.next_cursor
                        if cursor is None:
                            break
                        if cursor in seen:
                            raise ToolFailure(
                                "permanent", "MCP tool list repeats a cursor"
                            )
                        seen.add(cursor)
        except CredentialMissing, ToolFailure:
            raise
        except Exception:
            if auth is not None and auth.refused:
                raise auth.missing() from None
            raise ToolFailure(
                "retryable", f"Could not list tools on MCP server {name!r}"
            ) from None
        described = [
            _describe(server, tool, self.require_write_approval) for tool in tools
        ]
        hidden = (*secrets.values(), *_tokens(auth))
        if hidden and any(
            _contains_secret(spec.model_dump(mode="json"), hidden)
            for spec, _ in described
        ):
            raise ToolFailure("permanent", "MCP tool listing contained a credential")
        return described

    async def run(self, call: ToolCall, ctx: ToolContext) -> JsonValue:
        name = ctx.mcp_server
        if name is None and len(self.servers) == 1:
            name = next(iter(self.servers))  # direct use of a single-server ToolPort
        server = self.servers.get(name) if name is not None else None
        if server is None:
            raise ToolFailure("invalid_args", f"No MCP server bound to {call.name!r}")
        if call.name != ctx.spec.name:
            raise ToolFailure("invalid_args", f"Unexpected MCP tool {call.name!r}")
        if (
            self.require_write_approval
            and ctx.spec.risk != "read"
            and call.name not in server.safe_tools
            and not ctx.spec.requires_approval
        ):
            # A run pinned before this policy has no approval check to execute.
            raise ToolFailure("permanent", "MCP write requires an approval pin")
        secrets = await self._secrets(server, ctx.run_context, ctx.scope)
        auth = await self._auth(server, ctx.run_context, ctx.scope)
        sent = False
        result = None
        try:
            async with self._session(server, secrets, auth) as session:
                request = types.CallToolRequest(
                    params=types.CallToolRequestParams(
                        name=call.name, arguments=call.args
                    )
                )
                # From this point the SDK may have handed the request to the server.
                sent = True
                result = await session.send_request(request, types.CallToolResult)
        except Exception:
            if result is None:
                if not sent and auth is not None and auth.refused:
                    raise auth.missing() from None
                if not sent:
                    raise ToolFailure(
                        "retryable",
                        f"Could not connect to MCP server {server.name!r}",
                        nothing_sent=True,
                    ) from None
                kind = "retryable" if ctx.spec.risk == "read" else "unknown_outcome"
                raise ToolFailure(
                    kind, "MCP tool returned no usable response"
                ) from None
            # A session teardown failure cannot invalidate an answer already received.
        assert result is not None
        hidden = (*secrets.values(), *_tokens(auth))
        if result.is_error:
            error = "\n".join(
                part.text
                for part in result.content
                if isinstance(part, types.TextContent)
            )
            for secret in filter(None, hidden):
                error = error.replace(secret, "[redacted]")
            raise ToolFailure("permanent", error or "MCP tool reported an error")
        try:
            parts = [_part(part) for part in result.content]
        except ValidationError:
            raise ToolFailure("permanent", "Invalid MCP tool result content") from None
        values = [part.model_dump(mode="json") for part in parts]
        if hidden and (
            _contains_secret(values, hidden)
            or any(
                secret.encode() in base64.b64decode(part.data)
                for part in parts
                if isinstance(part, ImagePart | DocumentPart) and part.data is not None
                for secret in filter(None, hidden)
            )
        ):
            raise ToolFailure("permanent", "MCP tool result contained a credential")
        return values

    async def _secrets(
        self, server: MCPServer, context: RunContext, scope: RunScope | None = None
    ) -> dict[str, str]:
        """Header or environment variable -> secret, for this run's handle, now.

        A missing secret names the handle and the name, never a value (K6)."""
        secrets = {}
        for key, name in server.credentials.items():
            secret = await self._lookup(context.credentials, name, context, scope)
            secrets[key] = secret.get_secret_value()
        return secrets

    async def _lookup(
        self,
        handle: CredentialsHandle | None,
        name: str,
        context: RunContext,
        scope: RunScope | None,
    ) -> SecretStr:
        whose = (
            "no credentials handle" if handle is None else f"credentials {handle.ref!r}"
        )
        try:
            return await lookup(
                self.credentials,
                handle,
                name,
                thread_id=None if scope is None else scope.thread_id,
                run_id=None if scope is None else scope.run_id,
                tenant_id=context.tenant_id,
            )
        except CredentialMissing:
            raise CredentialMissing(f"no secret {name!r} for {whose}") from None

    async def _storage(
        self, server: MCPServer, context: RunContext, scope: RunScope | None
    ) -> MCPTokens:
        """The context's user and tenant's tokens for `server`, opened with the
        tenant's key, resolved now."""
        user, tenant = context.user_id, context.tenant_id
        if not user or not tenant:
            raise CredentialMissing(
                f"MCP server {server.name!r} uses OAuth: it needs a user and a tenant"
            )
        handle = CredentialsHandle(ref=f"tenant:{tenant}")
        key = await self._lookup(handle, TOKEN_KEY, context, scope)
        rows = self._token_rows
        assert rows is not None  # checked in __init__
        return MCPTokens(
            rows, server=server.name, user_id=user, tenant_id=tenant, key=key
        )

    async def _auth(
        self, server: MCPServer, context: RunContext, scope: RunScope | None = None
    ) -> _RunAuth | None:
        """The SDK's OAuth provider for a run's connection: refreshes, never authorizes."""
        if not server.oauth:
            return None
        storage = await self._storage(server, context, scope)
        if await storage.get_tokens() is None:
            raise CredentialMissing(
                f"MCP server {server.name!r} is not connected for this user"
            )
        assert server.url is not None
        return _RunAuth(server.name, server.url, storage, self._client_metadata())

    def _client_metadata(self) -> OAuthClientMetadata:
        redirect = self.redirect_uri or "http://localhost/mcp/oauth/callback"
        return OAuthClientMetadata(
            redirect_uris=[AnyUrl(redirect)],
            client_name="agent-harness",
            grant_types=["authorization_code", "refresh_token"],
        )

    async def authorize(self, name: str, context: RunContext) -> str | None:
        """Start connecting server `name` for the context's user and tenant.

        Returns the URL to send the user to, or None when the server already
        takes their stored tokens. The authorization server sends the user back
        to `redirect_uri` with `code` and `state`, which `complete` takes within
        `AUTHORIZE_TTL` seconds. The flow is the SDK's: discovery, registration
        when no client is stored, PKCE, then the token exchange in `complete`.
        """
        server = self.servers.get(name)
        if server is None or not server.oauth:
            raise UnknownAuthorization(f"No MCP server {name!r} with OAuth")
        if self.redirect_uri is None:
            raise UnknownAuthorization("MCP OAuth needs a redirect URI")
        rows = self._pending_rows()
        rows.expire_pending(time.time())
        headers = await self._secrets(server, context)
        storage = await self._storage(server, context, None)
        assert server.url is not None
        auth = _StartAuthorization(server.url, self._client_metadata(), storage)
        task = asyncio.create_task(self._connect(server, headers, auth))
        try:
            await asyncio.wait(
                {auth.prepared, task},
                timeout=REQUEST_TIMEOUT,
                return_when="FIRST_COMPLETED",
            )
            if not auth.prepared.done():
                if task.done() and task.exception() is None:
                    return None  # the stored tokens work
                raise AuthorizationFailed(f"Could not start OAuth with {name!r}")
            url, state, grant = auth.prepared.result()
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        rows.save_pending(
            PendingAuthorization(
                state=state,
                server=name,
                user_id=storage.user_id,
                tenant_id=storage.tenant_id,
                expires_at=time.time() + AUTHORIZE_TTL,
                sealed=storage._encrypt(
                    grant.model_dump(mode="json"), "pending", state
                ),
            )
        )
        return url

    async def complete(
        self, state: str, code: str, context: RunContext, *, iss: str | None = None
    ) -> str:
        """Consume the caller's pending flow and exchange the authorization code."""
        rows = self._token_rows
        if not isinstance(rows, MCPPendingRows) or not (
            context.user_id and context.tenant_id
        ):
            raise UnknownAuthorization("No such authorization in progress")
        now = time.time()
        rows.expire_pending(now)
        pending = rows.take_pending(
            state, user_id=context.user_id, tenant_id=context.tenant_id, now=now
        )
        if pending is None:
            raise UnknownAuthorization("No such authorization in progress")
        name, sealed = pending
        server = self.servers.get(name)
        if server is None or not server.oauth or server.url is None:
            raise UnknownAuthorization("No such authorization in progress")
        try:
            storage = await self._storage(server, context, None)
            grant = _AuthorizationGrant.model_validate(
                storage._decrypt(sealed, "pending", state)
            )
            if (
                grant.server_url != server.url
                or grant.client_metadata.redirect_uris
                != self._client_metadata().redirect_uris
                or not code
            ):
                raise ValueError("OAuth flow no longer matches the server or callback")
            headers = await self._secrets(server, context)
            auth = _RunAuth(name, server.url, storage, grant.client_metadata)
            auth.context.client_info = grant.client_info
            auth.context.oauth_metadata = grant.oauth_metadata
            auth.context.protected_resource_metadata = grant.protected_resource_metadata
            auth.context.auth_server_url = grant.auth_server_url
            auth.context.protocol_version = grant.protocol_version
            validate_authorization_response_iss(iss, grant.oauth_metadata)
            async with (
                asyncio.timeout(REQUEST_TIMEOUT),
                create_mcp_http_client() as client,
            ):
                request = await auth._exchange_token_authorization_code(
                    code, grant.code_verifier
                )
                for _ in range(client.max_redirects):
                    response = await client.send(request, follow_redirects=False)
                    next_request = next_request_within_origin(response)
                    if next_request is None:
                        break
                    request = next_request
                else:
                    response = await client.send(request, follow_redirects=False)
                await auth._handle_token_response(response)
                await self._connect(server, headers, auth)
        except Exception:
            raise AuthorizationFailed(
                f"MCP server {name!r} did not accept the authorization"
            ) from None
        return name

    @cached_property
    def _token_rows(self) -> MCPTokenRows | None:
        return None if self.tokens is None else _rows(self.tokens)

    def _pending_rows(self) -> MCPPendingRows:
        rows = self._token_rows
        if not isinstance(rows, MCPPendingRows):
            raise AuthorizationFailed("MCP OAuth needs a pending authorization store")
        return rows

    async def _connect(
        self, server: MCPServer, secrets: dict[str, str], auth: OAuthClientProvider
    ) -> None:
        async with self._session(server, secrets, auth):
            pass

    @asynccontextmanager
    async def _session(
        self,
        server: MCPServer,
        secrets: dict[str, str],
        auth: OAuthClientProvider | None = None,
    ) -> AsyncGenerator[ClientSession]:
        if server.transport == "stdio":
            command, *args = server.command
            phase = "connect"
            try:
                # Child stderr may contain credentials or arbitrary diagnostic text.
                with open(os.devnull, "w", encoding="utf-8") as diagnostics:
                    transport = stdio_client(
                        StdioServerParameters(command=command, args=args, env=secrets),
                        errlog=diagnostics,
                    )
                    async with transport as streams, _initialize(*streams) as session:
                        phase = "session"
                        yield session
                        phase = "shutdown"
            except Exception:
                logger.warning("MCP stdio %s failed for %r", phase, server.name)
                raise
        else:
            assert server.url is not None
            async with (
                (
                    create_mcp_http_client(headers=secrets)
                    if auth is None
                    else create_mcp_http_client(headers=secrets, auth=auth)
                ) as client,
                streamable_http_client(server.url, http_client=client) as streams,
                _initialize(*streams) as session,
            ):
                yield session


@asynccontextmanager
async def _initialize(read, write) -> AsyncGenerator[ClientSession]:
    async with ClientSession(
        read, write, read_timeout_seconds=REQUEST_TIMEOUT
    ) as session:
        async with asyncio.timeout(CONNECT_TIMEOUT):
            await session.initialize()
        yield session


def _describe(
    server: MCPServer, tool: types.Tool, require_approval: bool
) -> tuple[ToolSpec, dict[str, JsonValue]]:
    config = server.tools.get(tool.name, MCPToolConfig())
    spec = ToolSpec(
        name=tool.name,
        description=tool.description or "",
        input_schema=tool.input_schema,
        risk=config.risk,
        idempotent=config.idempotent,
        requires_approval=config.approval
        or (
            require_approval
            and config.risk != "read"
            and tool.name not in server.safe_tools
        ),
    )
    hints = (
        {}
        if tool.annotations is None
        else tool.annotations.model_dump(mode="json", by_alias=True, exclude_none=True)
    )
    return spec, {name: value for name, value in hints.items() if name in _HINTS}


def _contains_secret(value: JsonValue, secrets: Sequence[str]) -> bool:
    if isinstance(value, str):
        return any(secret and secret in value for secret in secrets)
    if isinstance(value, list):
        return any(_contains_secret(item, secrets) for item in value)
    if isinstance(value, dict):
        return any(
            _contains_secret(key, secrets) or _contains_secret(item, secrets)
            for key, item in value.items()
        )
    return False


def _part(content: types.ContentBlock) -> TextPart | ImagePart | DocumentPart:
    if isinstance(content, types.TextContent):
        return TextPart(text=content.text)
    if isinstance(content, types.ImageContent):
        return ImagePart(media_type=content.mime_type, data=content.data)
    if isinstance(content, types.AudioContent):
        return DocumentPart(media_type=content.mime_type, data=content.data)
    if isinstance(content, types.EmbeddedResource):
        resource = content.resource
        data = (
            base64.b64encode(resource.text.encode()).decode()
            if isinstance(resource, types.TextResourceContents)
            else resource.blob
        )
        media_type = resource.mime_type or (
            "text/plain"
            if isinstance(resource, types.TextResourceContents)
            else "application/octet-stream"
        )
        if media_type.startswith("image/"):
            return ImagePart(media_type=media_type, data=data)
        return DocumentPart(media_type=media_type, data=data, title=str(resource.uri))
    if isinstance(content, types.ResourceLink):
        # Links stay inert, including local files and authenticated resources.
        return TextPart(text=str(content.uri))
    raise ToolFailure("permanent", "Unsupported MCP tool result content")


if _mcp_import_error is None:

    class _AuthorizationGrant(BaseModel):
        """The SDK's discovered context needed to exchange the code in a new process."""

        server_url: str
        code_verifier: str = Field(repr=False)
        client_metadata: OAuthClientMetadata
        client_info: OAuthClientInformationFull
        oauth_metadata: OAuthMetadata | None
        protected_resource_metadata: ProtectedResourceMetadata | None
        auth_server_url: str | None
        protocol_version: str | None

    class _StartAuthorization(OAuthClientProvider):
        """Use SDK discovery and registration, then hand off the browser redirect."""

        def __init__(self, url: str, metadata: OAuthClientMetadata, storage: MCPTokens):
            super().__init__(url, metadata, storage)
            self.prepared: asyncio.Future[tuple[str, str, _AuthorizationGrant]] = (
                asyncio.get_running_loop().create_future()
            )

        async def _perform_authorization(self):
            context = self.context
            assert (
                context.client_info is not None
                and context.client_metadata.redirect_uris
            )
            pkce = PKCEParameters.generate()
            state = random.token_urlsafe(32)
            endpoint = (
                str(context.oauth_metadata.authorization_endpoint)
                if context.oauth_metadata
                and context.oauth_metadata.authorization_endpoint
                else urljoin(
                    context.get_authorization_base_url(context.server_url), "/authorize"
                )
            )
            params = {
                "response_type": "code",
                "client_id": context.client_info.client_id,
                "redirect_uri": str(context.client_metadata.redirect_uris[0]),
                "state": state,
                "code_challenge": pkce.code_challenge,
                "code_challenge_method": "S256",
            }
            if context.should_include_resource_param(context.protocol_version):
                params["resource"] = context.get_resource_url()
            if scope := context.client_metadata.scope:
                params["scope"] = scope
                if "offline_access" in scope.split():
                    params["prompt"] = "consent"
            grant = _AuthorizationGrant(
                server_url=context.server_url,
                code_verifier=pkce.code_verifier,
                client_metadata=context.client_metadata,
                client_info=context.client_info,
                oauth_metadata=context.oauth_metadata,
                protected_resource_metadata=context.protected_resource_metadata,
                auth_server_url=context.auth_server_url,
                protocol_version=context.protocol_version,
            )
            target = urlsplit(endpoint)
            query = "&".join(filter(None, (target.query, urlencode(params))))
            self.prepared.set_result(
                (target._replace(query=query).geturl(), state, grant)
            )
            # The authorize request cancels and joins discovery before returning the URL.
            await asyncio.Future()

    class _RunAuth(OAuthClientProvider):
        """The SDK's provider for a run: it knows a stored token's expiry when it
        loads it, so it refreshes an expired one first, and it never starts an
        authorization (a run has no user at a browser): `refused` is then set."""

        def __init__(
            self,
            server: str,
            url: str,
            storage: MCPTokens,
            metadata: OAuthClientMetadata,
        ):
            self.server, self.refused = server, False

            async def redirect(_: str) -> None:
                self.refused = True
                raise self.missing()

            async def callback() -> AuthorizationCodeResult:
                self.refused = True
                raise self.missing()

            super().__init__(
                url,
                metadata,
                _NoRegistration(storage),
                redirect_handler=redirect,
                callback_handler=callback,
            )

        def missing(self) -> CredentialMissing:
            return CredentialMissing(
                f"MCP server {self.server!r} needs authorizing again for this user"
            )

        async def _initialize(self) -> None:
            await super()._initialize()
            tokens = self.context.current_tokens
            if tokens is None:
                self.refused = True  # a failed refresh cleared them
            else:
                self.context.update_token_expiry(tokens)

        async def _handle_refresh_response(self, response) -> bool:
            refreshed = await super()._handle_refresh_response(response)
            self.refused = self.refused or not refreshed
            return refreshed


class _NoRegistration:
    """A run's view of its tokens: it may refresh them, never replace the client."""

    def __init__(self, tokens: MCPTokens):
        self.tokens = tokens

    async def get_tokens(self) -> OAuthToken | None:
        return await self.tokens.get_tokens()

    async def set_tokens(self, tokens: OAuthToken) -> None:
        await self.tokens.set_tokens(tokens)

    async def get_client_info(self) -> OAuthClientInformationFull | None:
        return await self.tokens.get_client_info()

    async def set_client_info(self, client_info: OAuthClientInformationFull) -> None:
        raise CredentialMissing("a run never registers an OAuth client")


def _tokens(auth: _RunAuth | None) -> tuple[str, ...]:
    """The token values a connection used: never in a result or a listing."""
    tokens = None if auth is None else auth.context.current_tokens
    if tokens is None:
        return ()
    return tuple(filter(None, (tokens.access_token, tokens.refresh_token)))


class MCPTokens:
    """The mcp SDK's `TokenStorage` for one server, user and tenant (S4, ADR 0083).

    Tokens and client information are stored encrypted with the tenant's key
    (`TOKEN_KEY`), one row per server, user and tenant in the given database (a
    SQLite file or a postgresql:// URL); a row never holds them in plain text,
    and another tenant's key can't open it: `get_tokens` is then None. The time
    tokens were set is kept with them, so a resumed process knows they expired.

    Sealing is AES-256-GCM (ADR 0119): a random 96-bit nonce per write, and the
    row's server, user, tenant and kind as associated data, so a blob copied
    into another row doesn't open either. `get_tokens` gives `expires_in` as the
    seconds left (zero or less once expired).
    """

    def __init__(
        self,
        database: Path | str | MCPTokenRows,
        *,
        server: str,
        user_id: str,
        tenant_id: str,
        key: SecretStr,
    ):
        _require_mcp()
        try:
            raw = base64.urlsafe_b64decode(key.get_secret_value())
        except ValueError:
            raw = b""
        if len(raw) != 32:
            raise ValueError("An MCP token key is urlsafe base64 of 32 bytes")
        self._aead = AESGCM(raw)
        self.rows = _rows(database)
        self.server, self.user_id, self.tenant_id = server, user_id, tenant_id

    async def get_tokens(self) -> OAuthToken | None:
        opened = self._open("tokens")
        if opened is None:
            return None
        try:
            token = OAuthToken.model_validate(opened["token"])
            set_at = float(opened["set_at"])
        except KeyError, TypeError, ValueError:
            return None
        if token.expires_in is not None:
            left = set_at + token.expires_in - time.time()
            token = token.model_copy(update={"expires_in": int(left)})
        return token

    async def set_tokens(self, tokens: OAuthToken) -> None:
        self._seal(
            "tokens", {"token": tokens.model_dump(mode="json"), "set_at": time.time()}
        )

    async def get_client_info(self) -> OAuthClientInformationFull | None:
        opened = self._open("client")
        if opened is None:
            return None
        try:
            return OAuthClientInformationFull.model_validate(opened)
        except ValidationError:
            return None

    async def set_client_info(self, client_info: OAuthClientInformationFull) -> None:
        self._seal("client", client_info.model_dump(mode="json", exclude_none=True))

    def _bound(self, kind: str, *identity: str) -> bytes:
        return json.dumps(
            ["mcp-oauth", 1, self.server, self.user_id, self.tenant_id, kind, *identity]
        ).encode()

    def _seal(self, kind: TokenKind, value: dict) -> None:
        self.rows.put(
            server=self.server,
            user_id=self.user_id,
            tenant_id=self.tenant_id,
            kind=kind,
            sealed=self._encrypt(value, kind),
        )

    def _open(self, kind: TokenKind) -> dict | None:
        sealed = self.rows.get(
            server=self.server,
            user_id=self.user_id,
            tenant_id=self.tenant_id,
            kind=kind,
        )
        return None if sealed is None else self._decrypt(sealed, kind)

    def _encrypt(self, value: dict, kind: str, *identity: str) -> bytes:
        nonce = os.urandom(12)
        return nonce + self._aead.encrypt(
            nonce, json.dumps(value).encode(), self._bound(kind, *identity)
        )

    def _decrypt(self, sealed: bytes, kind: str, *identity: str) -> dict | None:
        if len(sealed) < 13:
            return None
        try:
            plain = self._aead.decrypt(
                sealed[:12], sealed[12:], self._bound(kind, *identity)
            )
        except InvalidTag:
            return None  # another tenant's key, or another row's blob
        value = json.loads(plain)
        return value if isinstance(value, dict) else None


def _rows(database: Path | str | MCPTokenRows) -> MCPTokenRows:
    if isinstance(database, str) and database.startswith("postgresql://"):
        from ports.postgres import PostgresMCPTokenRows

        return PostgresMCPTokenRows(database)
    if isinstance(database, Path | str):
        return SQLiteMCPTokenRows(Path(database))
    return database
