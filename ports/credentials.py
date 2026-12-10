"""Credentials from the environment (K6, ADR 0049), which `doppler run --` fills."""

import os

from pydantic import SecretStr

from kernel.context import CredentialMissing, CredentialResolver, CredentialsHandle


class EnvCredentials(CredentialResolver):
    """The environment variable `name`; ignores the handle."""

    async def resolve(self, handle: CredentialsHandle | None, name: str) -> SecretStr:
        value = os.environ.get(name)
        if not value:
            raise CredentialMissing(f"environment variable {name!r} is not set")
        return SecretStr(value)
