"""The credentials broker (S4, #103, ADR 0083, ADR 0119): secrets from an existing secret manager.

Each resolver is a `CredentialResolver` (K6), so tools and the MCP adapter don't
change when one replaces `EnvCredentials`. A secret's path is the resolver's
`template` filled from the run's credentials handle and the secret's name: a
handle ref is `<kind>:<id>` (`user:42`, `tenant:acme`), so the fields are
`{kind}`, `{id}` and `{name}`. A missing or empty secret, no handle, or a handle
that isn't `<kind>:<id>` raises `CredentialMissing`; each lookup writes one
audit line (who, the secret's name, the run when known, how it ended), never
the value.

`SecretManagerCredentials` does the path, the audit line and the errors over a
`SecretStore`, the one thing a secret manager does here: read a path. Each
manager's store is built in this module, its SDK imported only here (invariant
1): `google-cloud-secret-manager` and `boto3` are optional extras
(`google-secrets`, `aws-secrets`), imported when their resolver is made; Doppler
is its REST API, through the standard library. Every read happens at the moment
of use (K6): nothing is cached, so a rotated or revoked secret takes effect on
the next lookup.
"""

import asyncio
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from string import Formatter
from typing import Any, Protocol

from pydantic import SecretStr

from contract.audit import AuditLine, AuditLog
from contract.extras import extra_imports
from kernel.context import CredentialMissing, CredentialResolver, CredentialsHandle

READ_TIMEOUT = 10  # seconds, for each manager's one read
TENANT_USER_KIND = "tenant-user"


class SecretStore(Protocol):
    async def read(self, path: str) -> str | None:
        """The secret at `path`, or None when there is none."""
        raise NotImplementedError


class SecretManagerCredentials(CredentialResolver):
    """The secret at `template` filled from the handle and the name, read from `store`.

    Also `RunLookups` (kernel/context.py): a tool's lookup names its thread, run
    and tenant in the audit line. A store that fails (not "there is none") is
    audited as `error` and its exception raised as it is; the tool step reports
    it as the tool's failure, and its message never reaches the audit line.
    """

    def __init__(
        self, store: SecretStore, *, template: str, audit: AuditLog | None = None
    ):
        self.store, self.template, self.audit = store, template, audit

    async def resolve(self, handle: CredentialsHandle | None, name: str) -> SecretStr:
        return await self.resolve_for(
            handle, name, thread_id=None, run_id=None, tenant_id=None
        )

    async def resolve_for(
        self,
        handle: CredentialsHandle | None,
        name: str,
        *,
        thread_id: str | None,
        run_id: str | None,
        tenant_id: str | None,
    ) -> SecretStr:
        who = None if handle is None else handle.ref
        kind, _, id_ = (who or "").partition(":")
        if tenant_id is None and kind == "tenant":
            tenant_id = id_ or None

        def audit(outcome: str) -> None:
            if self.audit is not None:
                self.audit.write(
                    AuditLine(
                        at=time.time(),
                        who=who,
                        tenant_id=tenant_id,
                        action="secret",
                        thread_id=thread_id,
                        run_id=run_id,
                        outcome=outcome,
                        detail={"name": name},
                    )
                )

        if not kind or not id_:
            audit("missing")
            raise CredentialMissing(f"no secret {name!r} without a <kind>:<id> handle")
        if kind == TENANT_USER_KIND:
            fields = {
                field
                for _, field, spec, conversion in Formatter().parse(self.template)
                if not spec and conversion is None
            }
            if not {"kind", "id"} <= fields:
                audit("missing")
                raise CredentialMissing("tenant-user secrets require {kind} and {id}")
        try:
            value = await self.store.read(self.path(kind, id_, name))
        except Exception:
            audit("error")
            raise
        if not value:
            audit("missing")
            raise CredentialMissing(f"no secret {name!r} for {who!r}")
        audit("found")
        return SecretStr(value)

    def path(self, kind: str, id_: str, name: str) -> str:
        return self.template.format(kind=kind, id=id_, name=name)


class _GoogleStore(SecretStore):
    def __init__(self, project: str):
        self.project = project
        self.client: Any = (
            None  # made at the first read, from Application Default Credentials
        )

    async def read(self, path: str) -> str | None:
        return await asyncio.to_thread(self._read, path)

    def _read(self, path: str) -> str | None:
        from google.api_core.exceptions import NotFound
        from google.cloud import secretmanager

        if self.client is None:
            self.client = secretmanager.SecretManagerServiceClient()
        name = f"projects/{self.project}/secrets/{path}/versions/latest"
        try:
            response = self.client.access_secret_version(
                name=name, timeout=READ_TIMEOUT
            )
        except NotFound:
            return None
        return response.payload.data.decode()


class GoogleSecretManagerCredentials(SecretManagerCredentials):
    """Google Secret Manager: `template` names a secret in `project`; its latest version."""

    def __init__(
        self,
        *,
        project: str,
        template: str = "{kind}-{id}-{name}",
        audit: AuditLog | None = None,
    ):
        with extra_imports("google-secrets"):
            import google.cloud.secretmanager  # noqa: F401  (the extra is installed)

        self.store: _GoogleStore = _GoogleStore(project)
        super().__init__(self.store, template=template, audit=audit)


class _AWSStore(SecretStore):
    def __init__(self, region: str):
        with extra_imports("aws-secrets"):
            import boto3
            from botocore.config import Config

        timeouts = Config(connect_timeout=READ_TIMEOUT, read_timeout=READ_TIMEOUT)
        self.client: Any = boto3.client(
            "secretsmanager", region_name=region, config=timeouts
        )

    async def read(self, path: str) -> str | None:
        return await asyncio.to_thread(self._read, path)

    def _read(self, path: str) -> str | None:
        try:
            response = self.client.get_secret_value(SecretId=path)
        except self.client.exceptions.ResourceNotFoundException:
            return None
        return response.get("SecretString")


class AWSSecretsManagerCredentials(SecretManagerCredentials):
    """AWS Secrets Manager: `template` is the secret's name in `region`."""

    def __init__(
        self,
        *,
        region: str,
        template: str = "{kind}/{id}/{name}",
        audit: AuditLog | None = None,
    ):
        self.store: _AWSStore = _AWSStore(region)
        super().__init__(self.store, template=template, audit=audit)


class _DopplerStore(SecretStore):
    api = "https://api.doppler.com"

    def __init__(self, project: str, config: str, token: SecretStr):
        self.project, self.config, self._token = project, config, token

    async def read(self, path: str) -> str | None:
        return await asyncio.to_thread(self._read, path)

    def _read(self, path: str) -> str | None:
        query = urllib.parse.urlencode(
            {"project": self.project, "config": self.config, "name": path}
        )
        request = urllib.request.Request(
            f"{self.api}/v3/configs/config/secret?{query}",
            headers={
                "Authorization": f"Bearer {self._token.get_secret_value()}",
                "Accept": "application/json",
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=READ_TIMEOUT) as response:
                body = json.loads(response.read())
        except urllib.error.HTTPError as error:
            if error.code == 404:
                return None
            # The status only: Doppler's body is never quoted.
            raise ConnectionError(f"Doppler answered HTTP {error.code}") from None
        return (body.get("value") or {}).get("computed")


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
        if token is None:
            if not os.environ.get("DOPPLER_TOKEN"):
                raise ValueError("DopplerCredentials needs a token or DOPPLER_TOKEN")
            token = SecretStr(os.environ["DOPPLER_TOKEN"])
        self.store: _DopplerStore = _DopplerStore(project, config, token)
        super().__init__(self.store, template=template, audit=audit)

    def path(self, kind: str, id_: str, name: str) -> str:
        return re.sub(r"[^A-Z0-9]", "_", super().path(kind, id_, name).upper())
