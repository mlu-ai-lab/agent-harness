"""The #230 spend allowance policy through the run API and local CLI."""

import json
from pathlib import Path

import pytest

from agents.cli import main, resume
from contract.spend import SpendLimit
from runtimes.wiring import Backend
from tests.support import PRICE, ScriptedModel, final, response

LEAD = "---\ndescription: Spend test agent\n---\nAnswer the task.\n"


def model_for_pause():
    return ScriptedModel({("llm:0",): response("Thinking"), ("llm:1",): final("Done")})


@pytest.mark.parametrize("format", ["answers", "resume", "action"])
async def test_tenant_allowance_requires_a_verified_same_tenant_admin(
    api_client, fake_oidc, format
):
    model = model_for_pause()
    api = await api_client(
        {"lead": LEAD},
        model,
        spend=[SpendLimit(scope="tenant", window="day", usd=PRICE)],
    )
    alice = api.client()
    thread, run, _ = await api.start(alice, "lead", "Answer")
    await api.wait(alice, thread, run, "paused")
    events = await api.stream(alice, thread, run)
    [interrupt] = events[-1].data["outcome"]["interrupts"]
    key = interrupt["id"]
    payload = {"option_id": "allow", "answerer": "fake-admin", "role": "tenant_admin"}
    if format == "answers":
        body = {"answers": {key: payload}}
    elif format == "resume":
        body = {"resume": [{"interruptId": key, "payload": payload}]}
    else:
        [card] = [e.data["value"] for e in events if e.data.get("name") == "a2ui"]
        body = {
            "version": "v0.9",
            "action": {
                "name": "answer",
                "surfaceId": card[0]["createSurface"]["surfaceId"],
                "sourceComponentId": "answer",
                "timestamp": "2026-12-19T00:00:00Z",
                "context": {**payload, "question_id": key, "option_id": ["allow"]},
            },
        }
    url = f"/threads/{thread}/runs/{run}/resume"

    _, secret = api.keys.create("admin", "acme")
    api_key = api.anonymous({"X-API-Key": secret})
    malformed = api.anonymous(
        fake_oidc.headers("alice", "acme", claims={"role": ["tenant_admin"]})
    )
    for caller in (alice, api_key, malformed):
        rejected = await caller.post(url, json=body)
        assert rejected.status_code == 403, rejected.text

    other_tenant = api.anonymous(
        fake_oidc.headers("admin", "globex", claims={"role": "tenant_admin"})
    )
    assert (await other_tenant.post(url, json=body)).status_code == 404
    assert len(model.requests) == 1
    assert Backend(api.database).recordings.decisions(run) == []

    admin = api.anonymous(
        fake_oidc.headers("admin", "acme", claims={"role": "tenant_admin"})
    )
    allowed = await admin.post(url, json=body)
    assert allowed.status_code == 200, allowed.text
    await api.wait(alice, thread, run, "done")
    [decision] = Backend(api.database).recordings.decisions(run)
    assert decision.decision.answerer == "admin"
    assert len(model.requests) == 2
    assert [
        line.outcome for line in api.audit() if line.action.endswith("/resume")
    ] == ["403", "403", "403", "404", "200"]


@pytest.mark.parametrize(
    ("scope", "option", "status"),
    [("tenant", "stop", "stopped"), ("user", "allow", "done")],
)
async def test_ordinary_caller_can_stop_tenant_spend_or_allow_user_spend(
    api_client, scope, option, status
):
    api = await api_client(
        {"lead": LEAD},
        model_for_pause(),
        spend=[SpendLimit(scope=scope, window="month", usd=PRICE)],
    )
    alice = api.client()
    thread, run, _ = await api.start(alice, "lead", "Answer")
    await api.wait(alice, thread, run, "paused")
    events = await api.stream(alice, thread, run)
    [interrupt] = events[-1].data["outcome"]["interrupts"]
    resumed = await alice.post(
        f"/threads/{thread}/runs/{run}/resume",
        json={"answers": {interrupt["id"]: {"option_id": option}}},
    )
    assert resumed.status_code == 200, resumed.text
    await api.wait(alice, thread, run, status)


def test_cli_cannot_grant_tenant_spend_without_s3_identity(
    tmp_path, monkeypatch, capsys
):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv(
        "HARNESS_SPEND", '[{"scope":"tenant","window":"day","usd":0.01}]'
    )
    Path("agents").mkdir()
    Path("agents/lead.md").write_text(LEAD)
    model = model_for_pause()

    assert main(["lead", "Answer", "--thread", "thread", "--json"], model=model) == 2
    [question] = json.loads(capsys.readouterr().out)["requests"]
    key = question["question_id"]
    assert resume(["thread", "--answer", key, "allow"], model=model) == 64
    assert "tenant admin" in capsys.readouterr().err
    assert len(model.requests) == 1
    assert resume(["thread", "--answer", key, "stop"], model=model) == 3
