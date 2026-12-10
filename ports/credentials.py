"""Credentials from the environment (K6, ADR 0049), which `doppler run --` fills."""

from pydantic import SecretStr

from kernel.context import CredentialResolver, CredentialsHandle


class EnvCredentials(CredentialResolver):
    """The environment variable `name`; ignores the handle."""

    async def resolve(self, handle: CredentialsHandle | None, name: str) -> SecretStr:
        raise NotImplementedError("#99: EnvCredentials.resolve")
