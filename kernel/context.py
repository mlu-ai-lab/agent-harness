"""The run context (K6, ADR 0049): who a run acts for, and with what.

Saved at run start with the run id, read back on every resume, and given
unchanged to every sub-agent. Tools see it as `ToolContext.run_context`,
observers as `RunInfo.context`. A run never holds a secret: only the handle is
saved, and a `CredentialResolver` looks the secret up at the moment of use.
"""

from typing import Literal, Protocol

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
