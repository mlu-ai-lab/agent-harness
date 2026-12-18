"""#181 (S5, ADR 0120): webhook route edges U68 leaves out: a secret looked up
through the credentials resolver, a signed body that isn't JSON, a redelivered
id with another body, and the delivery's audit line."""

import json
import time

import pytest
from pydantic import SecretStr, ValidationError

from server.app import WebhookSource
from tests.support import ScriptedModel, final
from tests.webhooks_kit import SECRET, headers

FILES = {"report": "---\ndescription: Reports\n---\nWrite the report.\n"}


class Secrets:
    """A CredentialResolver holding the webhook secret; logs each lookup."""

    def __init__(self):
        self.lookups = []

    async def resolve(self, handle, name):
        self.lookups.append((handle.ref if handle else None, name))
        return SecretStr(SECRET)


def source(**options):
    fields = {"agent": "report", "user_id": "bot", "tenant_id": "acme"}
    return WebhookSource(**(fields | options))


async def deliver(api, message_id, body, *, secret=SECRET, name="ci"):
    sender = api.anonymous()
    signed = headers(secret, message_id, int(time.time()), body)
    return await sender.post(f"/webhooks/{name}", content=body, headers=signed)


def test_a_source_names_one_secret():
    assert source(secret=SECRET).secret == SECRET
    assert source(secret_name="CI_WEBHOOK").secret_name == "CI_WEBHOOK"
    for wrong in ({}, {"secret": SECRET, "secret_name": "CI_WEBHOOK"}):
        with pytest.raises(ValidationError):
            source(**wrong)


async def test_a_named_secret_is_resolved_for_the_sources_tenant(api_client):
    secrets = Secrets()
    model = ScriptedModel({("llm:0",): final("reported")})
    api = await api_client(
        FILES,
        model,
        auth="header",
        credentials=secrets,
        webhooks={"ci": source(secret_name="CI_WEBHOOK")},
    )
    body = json.dumps({"build": 1}).encode()
    delivered = await deliver(api, "msg_1", body)
    assert delivered.status_code == 200, delivered.text
    assert secrets.lookups == [("tenant:acme", "CI_WEBHOOK")]
    refused = await deliver(api, "msg_2", body, secret="whsec_" + "B" * 32)
    assert refused.status_code == 401


async def test_signed_bodies_that_are_not_json_or_differ_start_nothing(api_client):
    model = ScriptedModel({("llm:0",): final("reported")})
    api = await api_client(
        FILES, model, auth="header", webhooks={"ci": source(secret=SECRET)}
    )
    assert (await deliver(api, "msg_1", b"not json")).status_code == 422
    body = json.dumps({"build": 1}).encode()
    first = await deliver(api, "msg_2", body)
    assert first.status_code == 200, first.text
    other = await deliver(api, "msg_2", json.dumps({"build": 2}).encode())
    assert other.status_code == 422
    alice = api.client("alice", "acme")
    thread, run = first.json()["thread_id"], first.json()["run_id"]
    listed = await api.wait(alice, thread, run, "done")
    assert listed["agent"] == "report"
    assert len(model.requests) == 1

    lines = [line for line in api.audit() if line.action == "POST /webhooks/{source}"]
    assert [(line.who, line.tenant_id, line.outcome) for line in lines] == [
        (None, None, "422"),  # not JSON: refused before it acted for anyone
        ("bot", "acme", "200"),
        ("bot", "acme", "422"),
    ]
    assert lines[1].detail == {"source": "ci", "webhook_id": "msg_2"}
