"""U62 and U63 (M2a, #176): auth and tenancy (S3, K6, ADR 0083).

The app verifies `fake_oidc`'s tokens and API keys from the Harness's database
(`api_client(auth="oidc")`). A route another ticket builds is checked only once
it exists: `require_route` raises that ticket's `NotImplementedError` until then.
"""

import pytest

from agents.tools import tool
from kernel.ports import ToolContext
from runtimes.wiring import Backend
from tests.server import LANGGRAPH_TABLES, leaks, rows, tables
from tests.support import ScriptedModel, backends, final, response, stub_xfail

LEAD = """---
description: Publishes a report
tools: [whoami, publish]
---
You publish reports.
"""
FILES = {"lead": LEAD}
SEEN: list[tuple[str | None, str | None]] = []


@tool
def whoami(ctx: ToolContext) -> str:
    """Say who the run acts for."""
    SEEN.append((ctx.run_context.user_id, ctx.run_context.tenant_id))
    return f"{ctx.run_context.user_id}@{ctx.run_context.tenant_id}"


@tool(risk="write", approval=True)
def publish(text: str) -> str:
    """Publish a report."""
    return "published"


class Contexts:
    """An observer that keeps each run's RunInfo.context."""

    def __init__(self):
        self.contexts = []

    def run_started(self, run):
        self.contexts.append((run.context.user_id, run.context.tenant_id))

    def effect_started(self, ctx, effect):
        pass

    def effect_finished(self, ctx, effect, result, usage):
        pass

    def run_finished(self, run, outcome):
        pass

    def human_requested(self, ctx, request):
        pass

    def human_resolved(self, ctx, request, decision):
        pass


def who_script():
    return {("llm:0",): response(calls=[("c0", "whoami", {})]), ("llm:1",): final("ok")}


def pause_script():
    return {
        ("llm:0",): response(calls=[("c0", "publish", {"text": "report"})]),
        ("llm:1",): final("published"),
    }


@pytest.fixture(autouse=True)
def fresh():
    SEEN.clear()


def counted(client, log):
    async def hook(request):
        log.append((request.method, request.url.path))

    client.event_hooks["request"].append(hook)
    return client


def require_route(api, method: str, path: str, owner: str) -> None:
    """Raise `owner`'s NotImplementedError while the app has no such route."""
    for route in api.app.routes:
        if getattr(route, "path", None) == path and method in getattr(
            route, "methods", ()
        ):
            return
    raise NotImplementedError(f"{owner}: the route {method} {path} doesn't exist yet")


# ---- U62 -------------------------------------------------------------------------


@stub_xfail("#176")
async def test_U62_a_verified_callers_user_and_tenant_fill_the_run_context(api_client):
    observer = Contexts()
    api = await api_client(
        FILES,
        ScriptedModel(who_script()),
        tools=[whoami, publish],
        observers=[observer],
    )
    client = api.client("alice", "acme")
    made = await client.post("/threads")
    assert made.status_code == 200
    thread = made.json()["thread_id"]
    # A body that names a user or tenant changes nothing.
    started = await client.post(
        f"/threads/{thread}/runs",
        json={
            "agent": "lead",
            "task": "Who am I?",
            "user_id": "mallory",
            "tenant_id": "evil",
            "context": {"user_id": "mallory", "tenant_id": "evil"},
        },
    )
    assert started.status_code == 200, started.text
    await api.wait(client, thread, started.json()["run_id"], "done")
    assert SEEN == [("alice", "acme")]
    assert observer.contexts == [("alice", "acme")]


@stub_xfail("#176")
async def test_U62_a_bad_or_missing_token_is_a_401_and_starts_nothing(
    api_client, fake_oidc
):
    model = ScriptedModel(who_script())
    api = await api_client(FILES, model, tools=[whoami, publish])
    alice = api.client("alice", "acme")
    thread = (await alice.post("/threads")).json()["thread_id"]
    oidc = fake_oidc
    bad = {
        "expired": oidc.headers("alice", "acme", expires_in=-60),
        "wrong issuer": oidc.headers("alice", "acme", issuer="https://other.example"),
        "wrong audience": oidc.headers("alice", "acme", audience="another-app"),
        "bad signature": oidc.headers("alice", "acme", foreign_key=True),
        "not a token": {"Authorization": "Bearer not.a.token"},
        "missing": {},
        "unknown API key": {"X-API-Key": "hk_not_a_key"},
    }
    for why, headers in bad.items():
        client = api.anonymous(headers)
        started = await client.post(
            f"/threads/{thread}/runs", json={"agent": "lead", "task": "Who am I?"}
        )
        assert started.status_code == 401, why
        assert (await client.post("/threads")).status_code == 401, why
    assert await api.runs(alice, thread) == []
    assert model.requests == [] and SEEN == []

    # After the issuer rotates its key, new tokens verify.
    oidc.rotate()
    rotated = api.client("alice", "acme")
    started = await rotated.post(
        f"/threads/{thread}/runs", json={"agent": "lead", "task": "Who am I?"}
    )
    assert started.status_code == 200, started.text


@stub_xfail("#176")
@pytest.mark.parametrize("tmp_stores", backends(None), indirect=True)
async def test_U62_an_api_key_acts_as_its_user_until_revoked(api_client):
    api = await api_client(FILES, ScriptedModel(who_script()), tools=[whoami, publish])
    record, secret = api.keys.create("carol", "acme")
    assert (record.user_id, record.tenant_id, record.revoked_at) == (
        "carol",
        "acme",
        None,
    )
    client = api.anonymous({"X-API-Key": secret})
    thread, run, _ = await api.start(client, "lead", "Who am I?")
    await api.wait(client, thread, run, "done")
    assert SEEN == [("carol", "acme")]
    assert leaks([secret], api.database) == {}, "an API key is stored only as a hash"
    api.keys.revoke(record.key_id)
    assert api.keys.verify(secret) is None
    assert (await client.post("/threads")).status_code == 401


@stub_xfail("#176")
async def test_U62_every_request_writes_one_audit_line(api_client):
    api = await api_client(
        FILES, ScriptedModel(pause_script()), tools=[whoami, publish]
    )
    alice = api.client("alice", "acme")
    thread, run, _ = await api.start(alice, "lead", "Publish")
    await api.wait(alice, thread, run, "paused")
    before = len(api.audit())

    sent: list[tuple[str, str]] = []
    alice = counted(api.client("alice", "acme"), sent)
    stranger = counted(api.anonymous(), sent)
    assert (await stranger.post("/threads")).status_code == 401
    events = await api.stream(alice, thread, run)
    interrupt = events[-1].data["outcome"]["interrupts"][0]
    answer = {"approved": True, "args_hash": interrupt["metadata"]["args_hash"]}
    resumed = await alice.post(
        f"/threads/{thread}/runs/{run}/resume",
        json={"answers": {interrupt["id"]: answer}},
    )
    assert resumed.status_code == 200
    await api.wait(alice, thread, run, "done")

    lines = api.audit()[before:]
    assert len(lines) == len(sent), "one line per request"
    refused = lines[0]
    assert (refused.who, refused.tenant_id, refused.outcome) == (None, None, "401")
    assert refused.action == "POST /threads"
    [approval] = [line for line in lines if line.action.endswith("/resume")]
    assert approval.action == "POST /threads/{thread_id}/runs/{run_id}/resume"
    assert (approval.who, approval.tenant_id) == ("alice", "acme")
    assert (approval.thread_id, approval.run_id, approval.outcome) == (
        thread,
        run,
        "200",
    )
    assert all(line.at > 0 for line in lines)
    assert [line.action for line in api.audit(tenant_id="acme")].count(
        approval.action
    ) == 1


# ---- U63 -------------------------------------------------------------------------

ROUTES = [
    pytest.param("GET", "/threads/{thread_id}/runs", None, "#176", id="list"),
    pytest.param(
        "GET", "/threads/{thread_id}/runs/{run_id}/stream", None, "#176", id="stream"
    ),
    pytest.param(
        "POST",
        "/threads/{thread_id}/runs/{run_id}/resume",
        {"answers": {}},
        "#176",
        id="resume",
    ),
    pytest.param(
        "POST",
        "/threads/{thread_id}/runs/{run_id}/input",
        {"message": "steer", "kind": "steer"},
        "#179",
        id="input",
    ),
    pytest.param(
        "POST", "/threads/{thread_id}/runs/{run_id}/cancel", None, "#179", id="cancel"
    ),
    pytest.param(
        "POST",
        "/threads/{thread_id}/runs/{run_id}/feedback",
        {"rating": 1},
        "#178",
        id="feedback",
    ),
    pytest.param(
        "GET",
        "/threads/{thread_id}/runs/{run_id}/feedback",
        None,
        "#178",
        id="feedback-list",
    ),
    pytest.param("GET", "/threads/{thread_id}/inspect", None, "#51", id="inspect"),
    pytest.param(
        "POST", "/threads/{thread_id}/fork", {"from_step": 0}, "#51", id="fork"
    ),
]


@stub_xfail("#176")
@pytest.mark.parametrize("tmp_stores", backends(None), indirect=True)
@pytest.mark.parametrize(("method", "path", "body", "owner"), ROUTES)
async def test_U63_another_tenants_thread_or_run_is_a_404(
    api_client, method, path, body, owner
):
    model = ScriptedModel(pause_script())
    api = await api_client(FILES, model, tools=[whoami, publish])
    alice = api.client("alice", "acme")
    thread, run, _ = await api.start(alice, "lead", "Publish")
    await api.wait(alice, thread, run, "paused")
    before = await api.stream(alice, thread, run)
    require_route(api, method, path, owner)

    bob = api.client("bob", "globex")
    url = path.format(thread_id=thread, run_id=run)
    answered = await bob.request(method, url, json=body)
    assert answered.status_code == 404, answered.text
    # The same user name in another tenant is another caller.
    alias = api.client("alice", "globex")
    assert (await alias.request(method, url, json=body)).status_code == 404

    [listed] = await api.runs(alice, thread)
    assert listed["status"] == "paused", "nothing changed"
    assert await api.stream(alice, thread, run) == before
    assert len(model.requests) == 1


@stub_xfail("#176")
@pytest.mark.parametrize("tmp_stores", backends(None), indirect=True)
async def test_U63_every_store_row_a_run_writes_carries_its_tenant(api_client):
    api = await api_client(
        FILES, ScriptedModel(pause_script()), tools=[whoami, publish]
    )
    alice = api.client("alice", "acme")
    thread, run, _ = await api.start(alice, "lead", "Publish")
    await api.wait(alice, thread, run, "paused")
    events = await api.stream(alice, thread, run)
    interrupt = events[-1].data["outcome"]["interrupts"][0]
    answer = {"approved": True, "args_hash": interrupt["metadata"]["args_hash"]}
    await alice.post(
        f"/threads/{thread}/runs/{run}/resume",
        json={"answers": {interrupt["id"]: answer}},
    )
    await api.wait(alice, thread, run, "done")

    # LangGraph's own tables, the migrations table and the thread fences (a token
    # per thread, no run content) are the only ones exempt.
    exempt = LANGGRAPH_TABLES | {"harness_migrations", "thread_fences"}
    checked = {t: cols for t, cols in tables(api.database).items() if t not in exempt}
    assert {"ledger", "outbox", "recordings", "approvals", "audit"} <= set(checked)
    for table, columns in checked.items():
        assert "tenant_id" in [c for c, _ in columns], table
        values = {row[0] for row in rows(api.database, table, ["tenant_id"])}
        assert values <= {"acme"}, (table, values)
    audit = Backend(api.database).audit.lines(tenant_id="acme")
    assert audit and all(line.tenant_id == "acme" for line in audit)
