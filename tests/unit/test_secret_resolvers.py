"""#103 (S4, ADR 0119): the secret-manager resolvers, each backend's read faked."""

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import ClassVar
from urllib.parse import parse_qs, urlparse

import pytest
from pydantic import SecretStr

from kernel.context import CredentialMissing, CredentialsHandle, RunContext
from kernel.ids import RunScope
from kernel.ports import ToolContext
from ports.secrets import (
    AWSSecretsManagerCredentials,
    DopplerCredentials,
    GoogleSecretManagerCredentials,
    SecretManagerCredentials,
)
from runtimes.wiring import Backend
from tests.server import FakeSecretManager

pytestmark = pytest.mark.unit

USER = CredentialsHandle(ref="user:42")
TENANT = CredentialsHandle(ref="tenant:acme")


def broker(tmp_path, template="{kind}-{id}-{name}", **secrets):
    store = FakeSecretManager(secrets)
    audit = Backend(tmp_path / "audit.sqlite").audit
    return store, audit, SecretManagerCredentials(store, template=template, audit=audit)


async def test_the_template_names_the_path_from_the_handle_and_the_name(tmp_path):
    store, _, resolver = broker(
        tmp_path, "{kind}/{id}/{name}", **{"tenant/acme/KEY": "k"}
    )
    assert (await resolver.resolve(TENANT, "KEY")).get_secret_value() == "k"
    assert store.lookups == ["tenant/acme/KEY"]


@pytest.mark.parametrize("ref", ["user42", ":42", "user:", ""])
async def test_a_handle_that_is_not_kind_and_id_is_missing(tmp_path, ref):
    store, audit, resolver = broker(tmp_path)
    with pytest.raises(CredentialMissing):
        await resolver.resolve(CredentialsHandle(ref=ref), "KEY")
    assert store.lookups == []
    [line] = audit.lines()
    assert (line.action, line.outcome) == ("secret", "missing")


async def test_an_empty_secret_is_missing(tmp_path):
    _, audit, resolver = broker(tmp_path, **{"user-42-KEY": ""})
    with pytest.raises(CredentialMissing):
        await resolver.resolve(USER, "KEY")
    assert [line.outcome for line in audit.lines()] == ["missing"]


async def test_no_handle_is_missing_and_audited_without_a_caller(tmp_path):
    store, audit, resolver = broker(tmp_path)
    with pytest.raises(CredentialMissing):
        await resolver.resolve(None, "KEY")
    assert store.lookups == []
    [line] = audit.lines()
    assert (line.who, line.outcome, line.detail) == (None, "missing", {"name": "KEY"})


async def test_a_tenant_handle_audits_its_tenant(tmp_path):
    _, audit, resolver = broker(tmp_path, **{"tenant-acme-KEY": "k"})
    await resolver.resolve(TENANT, "KEY")
    [line] = audit.lines(tenant_id="acme")
    assert (line.who, line.outcome) == ("tenant:acme", "found")


async def test_a_failed_read_is_audited_and_raised_without_its_message(tmp_path):
    class Broken:
        async def read(self, path):
            raise ConnectionError("upstream said: sk-SENTINEL")

    audit = Backend(tmp_path / "audit.sqlite").audit
    resolver = SecretManagerCredentials(Broken(), template="{name}", audit=audit)
    with pytest.raises(ConnectionError):
        await resolver.resolve(USER, "KEY")
    [line] = audit.lines()
    assert line.outcome == "error"
    assert "sk-SENTINEL" not in json.dumps(line.model_dump(mode="json"))


async def test_a_tool_lookup_names_its_run_and_tenant(tmp_path):
    _, audit, resolver = broker(tmp_path, **{"user-42-KEY": "v"})
    ctx = ToolContext(
        scope=RunScope(thread_id="t", run_id="r1", path=("tool:0",)),
        idempotency_key="k",
        attempt=1,
        spec={"name": "x", "description": "", "input_schema": {}},
        run_context=RunContext(user_id="42", tenant_id="acme", credentials=USER),
        credentials=resolver,
    )
    assert (await ctx.secret("KEY")).get_secret_value() == "v"
    [line] = audit.lines()
    assert (line.who, line.tenant_id, line.thread_id, line.run_id) == (
        "user:42",
        "acme",
        "t",
        "r1",
    )


async def test_without_an_audit_log_a_lookup_still_resolves():
    store = FakeSecretManager({"user-42-KEY": "v"})
    resolver = SecretManagerCredentials(store, template="{kind}-{id}-{name}")
    assert (await resolver.resolve(USER, "KEY")).get_secret_value() == "v"


# ---- Google Secret Manager ------------------------------------------------------------


class FakeGoogleClient:
    def __init__(self, secrets):
        self.secrets, self.names = secrets, []

    def access_secret_version(self, *, name, timeout=None):
        from google.api_core.exceptions import NotFound

        self.names.append(name)
        secret = name.split("/")[3]
        if secret not in self.secrets:
            raise NotFound(f"Secret [{name}] not found")

        class Payload:
            data = self.secrets[secret].encode()

        class Response:
            payload = Payload()

        return Response()


async def test_google_reads_the_latest_version_in_its_project():
    resolver = GoogleSecretManagerCredentials(project="proj")
    client = FakeGoogleClient({"user-42-KEY": "g"})
    resolver.store.client = client
    assert (await resolver.resolve(USER, "KEY")).get_secret_value() == "g"
    with pytest.raises(CredentialMissing):
        await resolver.resolve(USER, "ABSENT")
    assert client.names == [
        "projects/proj/secrets/user-42-KEY/versions/latest",
        "projects/proj/secrets/user-42-ABSENT/versions/latest",
    ]


# ---- AWS Secrets Manager --------------------------------------------------------------


async def test_aws_reads_the_secret_string_by_name():
    from botocore.stub import Stubber

    resolver = AWSSecretsManagerCredentials(region="eu-west-1")
    client = resolver.store.client
    with Stubber(client) as stub:
        stub.add_response(
            "get_secret_value",
            {"Name": "user/42/KEY", "SecretString": "a"},
            {"SecretId": "user/42/KEY"},
        )
        stub.add_client_error(
            "get_secret_value",
            service_error_code="ResourceNotFoundException",
            expected_params={"SecretId": "user/42/ABSENT"},
        )
        assert (await resolver.resolve(USER, "KEY")).get_secret_value() == "a"
        with pytest.raises(CredentialMissing):
            await resolver.resolve(USER, "ABSENT")
        stub.assert_no_pending_responses()


async def test_aws_raises_other_errors():
    from botocore.exceptions import ClientError
    from botocore.stub import Stubber

    resolver = AWSSecretsManagerCredentials(region="eu-west-1")
    with Stubber(resolver.store.client) as stub:
        stub.add_client_error("get_secret_value", service_error_code="AccessDenied")
        with pytest.raises(ClientError):
            await resolver.resolve(USER, "KEY")


# ---- Doppler --------------------------------------------------------------------------


class Doppler(BaseHTTPRequestHandler):
    secrets: ClassVar[dict[str, str]] = {}
    seen: ClassVar[list[tuple[dict, str]]] = []

    def do_GET(self):
        query = {k: v[0] for k, v in parse_qs(urlparse(self.path).query).items()}
        Doppler.seen.append((query, self.headers.get("Authorization", "")))
        value = Doppler.secrets.get(query.get("name", ""))
        if urlparse(self.path).path != "/v3/configs/config/secret" or value is None:
            body, status = b'{"messages":["Could not find requested secret"]}', 404
        else:
            body = json.dumps(
                {"name": query["name"], "value": {"raw": value, "computed": value}}
            ).encode()
            status = 200
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format, *args):
        pass


@pytest.fixture
def doppler_api():
    server = HTTPServer(("127.0.0.1", 0), Doppler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    Doppler.secrets, Doppler.seen = {}, []
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()


async def test_doppler_reads_the_upper_cased_name_with_its_token(doppler_api):
    Doppler.secrets = {"USER_A_B_42_GITHUB_TOKEN": "d"}
    resolver = DopplerCredentials(
        project="p", config="c", token=SecretStr("dp.st.TOKEN")
    )
    resolver.store.api = doppler_api
    handle = CredentialsHandle(ref="user:a.b-42")
    assert (await resolver.resolve(handle, "github-token")).get_secret_value() == "d"
    with pytest.raises(CredentialMissing):
        await resolver.resolve(handle, "absent")
    [(query, auth), _] = Doppler.seen
    assert query == {"project": "p", "config": "c", "name": "USER_A_B_42_GITHUB_TOKEN"}
    assert auth == "Bearer dp.st.TOKEN"


async def test_doppler_needs_a_token(monkeypatch):
    monkeypatch.delenv("DOPPLER_TOKEN", raising=False)
    with pytest.raises(ValueError, match="DOPPLER_TOKEN"):
        DopplerCredentials(project="p", config="c")
