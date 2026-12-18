"""The run context (K6, ADR 0049): who a run acts for, and with what.

Saved at run start with the run id, read back on every resume, and given
unchanged to every sub-agent. Tools see it as `ToolContext.run_context`,
observers as `RunInfo.context`. A run never holds a secret: only the handle is
saved, and a `CredentialResolver` looks the secret up at the moment of use.
"""

from typing import Literal, Protocol, runtime_checkable

from pydantic import BaseModel, SecretStr


class CredentialsHandle(BaseModel):
    ref: str  # whose credentials, e.g. "user:42"; never a secret


class RunContext(BaseModel):
    user_id: str | None = None
    tenant_id: str | None = None
    budget_usd: float | None = None  # K11 applies the tightest cap
    credentials: CredentialsHandle | None = None
    permissions: tuple[str, ...] = ()  # empty until M2 (S3)
    # Whose memory the run reads and writes (F3, ADR 0074); None: the agent file's.
    memory_scope: Literal["user", "tenant", "agent"] | None = None


class CredentialMissing(Exception):
    pass


class CredentialResolver(Protocol):
    async def resolve(self, handle: CredentialsHandle | None, name: str) -> SecretStr:
        """The secret `name` for `handle`; raises CredentialMissing."""
        raise NotImplementedError


@runtime_checkable
class RunLookups(Protocol):
    """Optional beside `CredentialResolver`: told which run a lookup is for, so
    its audit line can name the run and tenant (S4, ADR 0119). `ToolContext.secret`
    and the MCP adapter call it when the resolver has it, `resolve` otherwise."""

    async def resolve_for(
        self,
        handle: CredentialsHandle | None,
        name: str,
        *,
        thread_id: str | None,
        run_id: str | None,
        tenant_id: str | None,
    ) -> SecretStr:
        raise NotImplementedError


async def lookup(
    resolver: CredentialResolver,
    handle: CredentialsHandle | None,
    name: str,
    *,
    thread_id: str | None = None,
    run_id: str | None = None,
    tenant_id: str | None = None,
) -> SecretStr:
    """`resolver`'s secret `name` for `handle`, naming the run when it can listen."""
    if isinstance(resolver, RunLookups):
        return await resolver.resolve_for(
            handle, name, thread_id=thread_id, run_id=run_id, tenant_id=tenant_id
        )
    return await resolver.resolve(handle, name)
