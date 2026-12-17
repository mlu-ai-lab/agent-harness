"""The credentials broker (S4, #103, ADR 0083): secrets from an existing secret manager.

Each resolver is a `CredentialResolver` (K6), so tools and the MCP adapter don't
change when one replaces `EnvCredentials`. A secret's path is the resolver's
`template` filled from the run's credentials handle and the secret's name: a
handle ref is `<kind>:<id>` (`user:42`, `tenant:acme`), so the fields are
`{kind}`, `{id}` and `{name}`. A missing secret, or no handle, raises
`CredentialMissing`; each lookup writes one audit line, never the value.

`SecretManagerCredentials` does the path, the audit line and the errors over a
`SecretStore`, the one thing a secret manager does here: read a path. Each
manager's store is built in this module, its SDK imported only here (invariant
1): `google-cloud-secret-manager` and `boto3` are optional extras; Doppler is its
REST API.
"""

from typing import Protocol

from pydantic import SecretStr

from contract.audit import AuditLog
from kernel.context import CredentialResolver, CredentialsHandle


class SecretStore(Protocol):
    async def read(self, path: str) -> str | None:
        """The secret at `path`, or None when there is none."""
        raise NotImplementedError


class SecretManagerCredentials(CredentialResolver):
    def __init__(
        self, store: SecretStore, *, template: str, audit: AuditLog | None = None
    ):
        self.store, self.template, self.audit = store, template, audit

    async def resolve(self, handle: CredentialsHandle | None, name: str) -> SecretStr:
        raise NotImplementedError("#103: SecretManagerCredentials.resolve (S4)")


class GoogleSecretManagerCredentials(SecretManagerCredentials):
    """Google Secret Manager: `template` names a secret in `project`; its latest version."""

    def __init__(
        self,
        *,
        project: str,
        template: str = "{kind}-{id}-{name}",
        audit: AuditLog | None = None,
    ):
        raise NotImplementedError("#103: GoogleSecretManagerCredentials (S4)")


class AWSSecretsManagerCredentials(SecretManagerCredentials):
    """AWS Secrets Manager: `template` is the secret's name in `region`."""

    def __init__(
        self,
        *,
        region: str,
        template: str = "{kind}/{id}/{name}",
        audit: AuditLog | None = None,
    ):
        raise NotImplementedError("#103: AWSSecretsManagerCredentials (S4)")


class DopplerCredentials(SecretManagerCredentials):
    """Doppler: the filled `template`, upper-cased with every other character than
    a letter or digit an underscore, names a secret in one project and config,
    read with a service token (DOPPLER_TOKEN unless given)."""

    def __init__(
        self,
        *,
        project: str,
        config: str,
        template: str = "{kind}_{id}_{name}",
        token: SecretStr | None = None,
        audit: AuditLog | None = None,
    ):
        raise NotImplementedError("#103: DopplerCredentials (S4)")
