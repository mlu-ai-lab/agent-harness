"""SM1 (M2a, #103): each secret-manager resolver against its real service (S4, ADR 0083).

Each backend holds two fixed secrets for the handle `user:sm1`, made once by Mi
outside the tests: `PROBE` with the value `sm1-probe-value`, at the resolver's
default template's path, and nothing for `ABSENT`. A backend is skipped while
its credentials are unset; nothing here runs in CI until they are set.

| Backend | Set to run | `PROBE`'s path |
|---|---|---|
| Google Secret Manager | `HARNESS_SM1_GCP_PROJECT` and Application Default Credentials | `user-sm1-PROBE` |
| AWS Secrets Manager | `HARNESS_SM1_AWS_REGION` and AWS credentials (`AWS_ACCESS_KEY_ID` or `AWS_PROFILE`) | `user/sm1/PROBE` |
| Doppler | `DOPPLER_TOKEN`, `HARNESS_SM1_DOPPLER_PROJECT` and `HARNESS_SM1_DOPPLER_CONFIG` | `USER_SM1_PROBE` |
"""

import json
import os

import pytest

from contract.audit import AuditLine
from kernel.context import CredentialMissing, CredentialsHandle
from tests.support import stub_xfail

HANDLE = CredentialsHandle(ref="user:sm1")
VALUE = "sm1-probe-value"


class Lines:
    """An AuditLog in memory."""

    def __init__(self):
        self.written: list[AuditLine] = []

    def write(self, line):
        self.written.append(line)

    def lines(self, *, tenant_id=None):
        return [
            x for x in self.written if tenant_id is None or x.tenant_id == tenant_id
        ]


def needs(*names):
    missing = [n for n in names if not os.environ.get(n)]
    if missing:
        pytest.skip(f"SM1 needs {', '.join(missing)}; skipped while unset")


def google(audit):
    needs("HARNESS_SM1_GCP_PROJECT")
    from ports.secrets import GoogleSecretManagerCredentials

    return GoogleSecretManagerCredentials(
        project=os.environ["HARNESS_SM1_GCP_PROJECT"], audit=audit
    )


def aws(audit):
    needs("HARNESS_SM1_AWS_REGION")
    if not (os.environ.get("AWS_ACCESS_KEY_ID") or os.environ.get("AWS_PROFILE")):
        pytest.skip("SM1 needs AWS credentials; skipped while unset")
    from ports.secrets import AWSSecretsManagerCredentials

    return AWSSecretsManagerCredentials(
        region=os.environ["HARNESS_SM1_AWS_REGION"], audit=audit
    )


def doppler(audit):
    needs("DOPPLER_TOKEN", "HARNESS_SM1_DOPPLER_PROJECT", "HARNESS_SM1_DOPPLER_CONFIG")
    from ports.secrets import DopplerCredentials

    return DopplerCredentials(
        project=os.environ["HARNESS_SM1_DOPPLER_PROJECT"],
        config=os.environ["HARNESS_SM1_DOPPLER_CONFIG"],
        audit=audit,
    )


@stub_xfail("#103")
@pytest.mark.parametrize(
    "make", [google, aws, doppler], ids=["google", "aws", "doppler"]
)
async def test_SM1_a_resolver_reads_fixed_secrets_through_its_template(make):
    audit = Lines()
    resolver = make(audit)
    secret = await resolver.resolve(HANDLE, "PROBE")
    assert secret.get_secret_value() == VALUE
    with pytest.raises(CredentialMissing) as missing:
        await resolver.resolve(HANDLE, "ABSENT")
    assert VALUE not in str(missing.value)
    with pytest.raises(CredentialMissing):
        await resolver.resolve(None, "PROBE")
    outcomes = [(x.who, x.outcome, x.detail.get("name")) for x in audit.lines()]
    assert outcomes[:2] == [
        ("user:sm1", "found", "PROBE"),
        ("user:sm1", "missing", "ABSENT"),
    ]
    assert VALUE not in json.dumps([x.model_dump(mode="json") for x in audit.lines()])
