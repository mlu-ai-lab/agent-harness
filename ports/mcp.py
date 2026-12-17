"""MCP tools (P3, ADR 0048): the one module that imports mcp.

Every MCP tool is a non-idempotent `write` unless its `MCPToolConfig` says
otherwise; server annotations never change a `ToolSpec` (invariant 12). Each
run pins its servers' tool lists in its pin step and connects with secrets
resolved for its own run context.
"""

import asyncio
import base64
from collections.abc import AsyncGenerator, Sequence
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

from mcp import ClientSession, StdioServerParameters, stdio_client, types
from mcp.client.streamable_http import create_mcp_http_client, streamable_http_client
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken
from pydantic import BaseModel, ConfigDict, Field, JsonValue, SecretStr, ValidationError

from contract.messages import DocumentPart, ImagePart, TextPart
from kernel.context import (
    CredentialMissing,
    CredentialResolver,
    CredentialsHandle,
    RunContext,
)
from kernel.effects import ToolCall, ToolFailure, ToolSpec
from kernel.ports import ToolContext, ToolPort

CONNECT_TIMEOUT = 10
REQUEST_TIMEOUT = 30
_HINTS = {"readOnlyHint", "destructiveHint", "idempotentHint", "openWorldHint"}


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
    # streamable_http with OAuth (S4, #103): the mcp SDK's OAuthClientProvider over
    # the run's user and tenant's MCPTokens, encrypted with the tenant's TOKEN_KEY
    oauth: bool = False


# The secret, resolved for the handle `tenant:<tenant_id>`, that encrypts that
# tenant's MCP OAuth tokens (S4): a Fernet key (urlsafe base64 of 32 bytes).
TOKEN_KEY = "MCP_TOKEN_KEY"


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
        tokens: Path | str | None = None,  # the database MCPTokens live in (S4)
    ):
        if any(server.oauth for server in servers):
            raise NotImplementedError("#103: MCP servers with OAuth (S4)")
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
        secrets = await self._secrets(server, context.credentials)
        tools: list[types.Tool] = []
        try:
            async with self._session(server, secrets) as session:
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
            raise ToolFailure(
                "retryable", f"Could not list tools on MCP server {name!r}"
            ) from None
        described = [_describe(server, tool) for tool in tools]
        if secrets and any(
            _contains_secret(spec.model_dump(mode="json"), tuple(secrets.values()))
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
        secrets = await self._secrets(server, ctx.run_context.credentials)
        sent = False
        result = None
        try:
            async with self._session(server, secrets) as session:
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
        if result.is_error:
            error = "\n".join(
                part.text
                for part in result.content
                if isinstance(part, types.TextContent)
            )
            for secret in filter(None, secrets.values()):
                error = error.replace(secret, "[redacted]")
            raise ToolFailure("permanent", error or "MCP tool reported an error")
        try:
            parts = [_part(part) for part in result.content]
        except ValidationError:
            raise ToolFailure("permanent", "Invalid MCP tool result content") from None
        values = [part.model_dump(mode="json") for part in parts]
        if secrets and (
            _contains_secret(values, tuple(secrets.values()))
            or any(
                secret.encode() in base64.b64decode(part.data)
                for part in parts
                if isinstance(part, ImagePart | DocumentPart) and part.data is not None
                for secret in filter(None, secrets.values())
            )
        ):
            raise ToolFailure("permanent", "MCP tool result contained a credential")
        return values

    async def _secrets(
        self, server: MCPServer, handle: CredentialsHandle | None
    ) -> dict[str, str]:
        """Header or environment variable -> secret, for this run's handle, now.

        A missing secret names the handle and the name, never a value (K6)."""
        whose = (
            "no credentials handle" if handle is None else f"credentials {handle.ref!r}"
        )
        secrets = {}
        for key, name in server.credentials.items():
            try:
                secret = await self.credentials.resolve(handle, name)
            except CredentialMissing:
                raise CredentialMissing(f"no secret {name!r} for {whose}") from None
            secrets[key] = secret.get_secret_value()
        return secrets

    @asynccontextmanager
    async def _session(
        self, server: MCPServer, secrets: dict[str, str]
    ) -> AsyncGenerator[ClientSession]:
        if server.transport == "stdio":
            command, *args = server.command
            transport = stdio_client(
                StdioServerParameters(command=command, args=args, env=secrets)
            )
            async with transport as streams, _initialize(*streams) as session:
                yield session
        else:
            assert server.url is not None
            async with (
                create_mcp_http_client(headers=secrets) as client,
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
    server: MCPServer, tool: types.Tool
) -> tuple[ToolSpec, dict[str, JsonValue]]:
    config = server.tools.get(tool.name, MCPToolConfig())
    spec = ToolSpec(
        name=tool.name,
        description=tool.description or "",
        input_schema=tool.input_schema,
        risk=config.risk,
        idempotent=config.idempotent,
        requires_approval=config.approval,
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


class MCPTokens:
    """The mcp SDK's `TokenStorage` for one server, user and tenant (S4, ADR 0083).

    Tokens and client information are stored encrypted with the tenant's key
    (`TOKEN_KEY`), one row per server, user and tenant in the given database (a
    SQLite file or a postgresql:// URL); a row never holds them in plain text,
    and another tenant's key can't open it: `get_tokens` is then None. The time
    tokens were set is kept with them, so a resumed process knows they expired.
    """

    def __init__(
        self,
        database: Path | str,
        *,
        server: str,
        user_id: str,
        tenant_id: str,
        key: SecretStr,
    ):
        raise NotImplementedError("#103: MCPTokens (S4)")

    async def get_tokens(self) -> OAuthToken | None:
        raise NotImplementedError("#103: MCPTokens.get_tokens (S4)")

    async def set_tokens(self, tokens: OAuthToken) -> None:
        raise NotImplementedError("#103: MCPTokens.set_tokens (S4)")

    async def get_client_info(self) -> OAuthClientInformationFull | None:
        raise NotImplementedError("#103: MCPTokens.get_client_info (S4)")

    async def set_client_info(self, client_info: OAuthClientInformationFull) -> None:
        raise NotImplementedError("#103: MCPTokens.set_client_info (S4)")
