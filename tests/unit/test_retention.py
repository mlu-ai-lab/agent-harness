"""Retention (S9, #128, ADR 0140), beyond U71.

U71 also needs mid-run input (#177) and feedback (#178); these tests run its
scenario without them, and the edges U71 leaves out: a thread whose later run
is kept, a busy thread, the route, the windows' parsing, outbox numbers after a
delete, and that every table is listed as deleted or kept.
"""

import asyncio
import json
import time
from decimal import Decimal

import pytest

from contract.fence import fenced
from contract.ledger import LedgerExtension
from contract.retention import (
    KEPT_TABLES,
    KEYED_TABLES,
    RUN_TABLES,
    THREAD_TABLES,
    due,
    parse_windows,
    retain,
)
from kernel.effects import ToolCall, ToolFailure, ToolSpec
from kernel.ids import RunScope, idempotency_key
from kernel.ports import ToolContext
from runtimes.langgraph import LangGraphStores
from runtimes.wiring import Backend
from server.app import create_app
from server.auth import Authenticator, api_keys
from tests.server import API, database_text, service_harness, tables
from tests.spec.test_retention import (
    FILES,
    SENTINEL,
    holding,
    interrupts,
    model,
    note_tool,
)
from tests.support import PRICE, ScriptedModel, backends, final, response

BOTH = pytest.mark.parametrize("tmp_stores", backends(None), indirect=True)
# The LangGraph checkpointer's own tables, deleted through `delete_thread`.
CHECKPOINTER = {
    "checkpoints",
    "writes",
    "checkpoint_blobs",
    "checkpoint_writes",
    "checkpoint_migrations",
}


class LastEcho(dict):
    """As U71's script, for a thread whose transcript holds earlier runs'
    sentinels: the newest one is the run's."""

    def __missing__(self, path):
        def answer(request):
            word = SENTINEL.findall(json.dumps(request.messages))[-1]
            if path == ("llm:0",):
                return response(calls=[("call_0", "note", {"text": word})])
            return final(f"{word} noted")

        return answer


async def approved_run(api, client, sentinel, *, finish=True, thread=None):
    """A run that pauses on `note`, is approved and ends; `finish=False` leaves
    it paused. On `thread` when given, else a new one."""
    if thread is None:
        thread, run, _ = await api.start(client, "lead", f"Note {sentinel}")
    else:
        started = await client.post(
            f"/threads/{thread}/runs",
            json={"agent": "lead", "task": f"Note {sentinel}"},
        )
        assert started.status_code == 200, started.text
        run = started.json()["run_id"]
    await api.wait(client, thread, run, "paused")
    if not finish:
        return thread, run
    [asked] = interrupts(await api.stream(client, thread, run))
    decision = {"approved": True, "args_hash": asked["metadata"]["args_hash"]}
    resumed = await client.post(
        f"/threads/{thread}/runs/{run}/resume",
        json={"answers": {asked["id"]: decision}},
    )
    assert resumed.status_code == 200, resumed.text
    await api.wait(client, thread, run, "done")
    return thread, run


def just_retention(monkeypatch, api, clock, *argv, days=None):
    from agents.cli import retention

    monkeypatch.setenv("HARNESS_DATABASE", str(api.database))
    monkeypatch.setenv("HARNESS_RETENTION_DAYS", json.dumps(days or {"acme": 7}))
    return retention(list(argv), clock=clock)


@BOTH
async def test_retention_with_feedback(api_client, fake_clock, monkeypatch):
    """U71's checks on runs that pause, get approved and receive feedback."""
    scripted = model()
    api = await api_client(FILES, scripted, auth="header", tools=[note_tool()])
    alice, bob = api.client("alice", "acme"), api.client("bob", "globex")
    old = await approved_run(api, alice, "SENT-acme")
    theirs = await approved_run(api, bob, "SENT-globex")
    paused = await approved_run(api, alice, "SENT-paused", finish=False)
    for client, (thread, run), comment in (
        (alice, old, "SENT-feedback-acme"),
        (bob, theirs, "SENT-feedback-globex"),
    ):
        feedback = await client.post(
            f"/threads/{thread}/runs/{run}/feedback",
            json={"rating": "up", "comment": comment},
        )
        assert feedback.status_code == 200, feedback.text
    calls = sum("SENT-acme" in json.dumps(r.messages) for r in scripted.requests)
    database = api.database
    audit = [line for line in api.audit("acme") if line.thread_id == old[0]]
    assert audit and len(holding(database, "SENT-acme")) > 5

    fake_clock.days(8)
    assert just_retention(monkeypatch, api, fake_clock, "--dry-run") == 0
    assert len(holding(database, "SENT-acme")) > 5
    assert holding(database, "SENT-feedback-acme") == ["feedback"]
    assert just_retention(monkeypatch, api, fake_clock) == 0

    assert holding(database, "SENT-acme") == []
    assert holding(database, "SENT-feedback-acme") == []
    assert holding(database, "SENT-feedback-globex") == ["feedback"]
    marks = database_text(database).get("model_call_marks", "")
    assert old[0] not in marks and old[1] not in marks
    stores = Backend(database)
    assert stores.recordings.run(old[1]) == []
    stub = stores.retention.get(*old)
    assert stub is not None
    assert (stub.thread_id, stub.run_id, stub.tenant_id) == (*old, "acme")
    key = idempotency_key(RunScope(thread_id=old[0], run_id=old[1], path=("tool:0.0",)))
    assert stub.ledger_keys == [key]
    assert Decimal(str(stub.cost_usd)) == PRICE * calls
    assert stub.ended_at <= fake_clock()
    assert [line for line in api.audit("acme") if line.thread_id == old[0]] == audit

    assert holding(database, "SENT-globex") and holding(database, "SENT-paused")
    assert stores.retention.get(*theirs) is None
    assert stores.retention.get(*paused) is None
    assert [r["status"] for r in await api.runs(alice, paused[0])] == ["paused"]
    # The retained run is gone from its thread's listing; the thread is still acme's.
    assert await api.runs(alice, old[0]) == []
    assert (await bob.get(f"/threads/{old[0]}/runs")).status_code == 404

    ran = []

    class Counted:
        async def run(self, call, ctx):
            ran.append(call)
            return "noted again"

    for idempotent in (False, True):
        spec = ToolSpec(
            name="note",
            description="Note a text.",
            input_schema={"type": "object"},
            risk="write",
            idempotent=idempotent,
        )
        tools = LedgerExtension(stores.ledger).wrap_tools(Counted())
        ctx = ToolContext(
            scope=RunScope(thread_id=old[0], run_id=old[1], path=("tool:0.0",)),
            idempotency_key=key,
            attempt=2,
            spec=spec,
        )
        with pytest.raises(ToolFailure) as failed:
            await tools.run(ToolCall(id="call_0", name="note", args={}), ctx)
        assert failed.value.kind == "unknown_outcome"
    assert ran == []

    before = database_text(database)
    assert just_retention(monkeypatch, api, fake_clock) == 0
    assert database_text(database) == before

    fake_clock.days(23)
    assert just_retention(monkeypatch, api, fake_clock) == 0
    assert holding(database, "SENT-globex") == []
    assert stores.retention.get(*theirs) is not None
    assert holding(database, "SENT-paused")

    # The paused run still finishes after the job ran around it.
    [asked] = interrupts(await api.stream(alice, *paused))
    decision = {"approved": True, "args_hash": asked["metadata"]["args_hash"]}
    resumed = await alice.post(
        f"/threads/{paused[0]}/runs/{paused[1]}/resume",
        json={"answers": {asked["id"]: decision}},
    )
    assert resumed.status_code == 200, resumed.text
    await api.wait(alice, *paused, "done")


@BOTH
async def test_a_thread_keeps_its_state_while_a_later_run_is_kept(api_client):
    """The first run's own rows go; the thread's checkpoints stay for the second
    run, which continues from them (ADR 0095), and a third run still starts."""
    api = await api_client(
        FILES, ScriptedModel(LastEcho()), auth="header", tools=[note_tool()]
    )
    alice = api.client("alice", "acme")
    thread, first = await approved_run(api, alice, "SENT-first")
    _, second = await approved_run(api, alice, "SENT-second", thread=thread)
    stores = LangGraphStores(api.database)
    ended = {run.run_id: run for run in stores.retention.ended()}
    assert [ended[first].latest, ended[second].latest] == [False, True]
    between = (ended[first].ended_at + ended[second].ended_at) / 2
    now = ended[second].ended_at + 1
    window = (now - between) / 86400

    assert retain(stores, now=now, windows={"acme": window}) == 1
    assert stores.retention.get(thread, first) is not None
    assert stores.retention.get(thread, second) is None
    assert stores.recordings.run(first) == []
    assert stores.recordings.run(second) != []
    assert [r["run_id"] for r in await api.runs(alice, thread)] == [second]
    assert CHECKPOINTER & set(holding(api.database, "SENT-second"))

    _, third = await approved_run(api, alice, "SENT-third", thread=thread)
    assert [r["run_id"] for r in await api.runs(alice, thread)] == [second, third]


@BOTH
async def test_a_busy_thread_waits_for_the_next_job(api_client):
    api = await api_client(FILES, model(), auth="header", tools=[note_tool()])
    alice = api.client("alice", "acme")
    old = await approved_run(api, alice, "SENT-busy")
    stores = LangGraphStores(api.database)
    [run] = stores.retention.ended()
    now = run.ended_at + 31 * 86400
    fence = stores.threads.acquire(old[0])
    try:
        assert retain(stores, now=now, windows={}) == 0
    finally:
        stores.threads.release(fence)
    assert stores.retention.get(*old) is None
    assert retain(stores, now=now, windows={}) == 1
    assert retain(stores, now=now, windows={}) == 0


@BOTH
async def test_forget_under_a_stale_fence_writes_nothing(api_client):
    from contract.fence import StaleFence

    api = await api_client(FILES, model(), auth="header", tools=[note_tool()])
    alice = api.client("alice", "acme")
    old = await approved_run(api, alice, "SENT-stale")
    stores = LangGraphStores(api.database)
    [run] = stores.retention.ended()
    stale = stores.threads.acquire(old[0])
    stores.threads.release(stale)
    newer = stores.threads.acquire(old[0])
    try:
        with fenced(stale), pytest.raises(StaleFence):
            stores.retention.forget(run)
    finally:
        stores.threads.release(newer)
    assert stores.retention.get(*old) is None
    assert holding(api.database, "SENT-stale")


@pytest.mark.parametrize("tmp_stores", ["postgres"], indirect=True)
async def test_retention_waits_for_workers_and_forgets_run_requests(api_client):
    from contract.runs import RunRequest
    from ports.postgres import PostgresLeaseStore

    api = await api_client(FILES, model(), auth="header", tools=[note_tool()])
    alice = api.client("alice", "acme")
    thread, old = await approved_run(api, alice, "SENT-worker")
    stores = LangGraphStores(api.database)
    stores.requests.put(
        thread,
        RunRequest(run_id=old, agent="lead", task="SENT-worker", code_version="v1"),
    )
    leases = PostgresLeaseStore(api.database)
    leases.enqueue(thread, "later", code_version="v1")
    [run] = stores.retention.ended()
    now = run.ended_at + 31 * 86400

    assert retain(stores, now=now, windows={}) == 0
    fence = stores.threads.acquire(thread)
    try:
        assert leases.claim("worker", code_version="v1", ttl_s=30) is None
    finally:
        stores.threads.release(fence)
    lease = leases.claim("worker", code_version="v1", ttl_s=30)
    assert lease is not None
    assert retain(stores, now=now, windows={}) == 0
    leases.renew(lease, ttl_s=30)
    leases.release(lease)

    assert retain(stores, now=now, windows={}) == 1
    assert stores.requests.get(thread, old) is None
    assert holding(api.database, "SENT-worker") == []


@BOTH
async def test_the_route_runs_the_job(api_client, monkeypatch):
    api = await api_client(FILES, model(), auth="header", tools=[note_tool()])
    alice = api.client("alice", "acme")
    old = await approved_run(api, alice, "SENT-route")
    window = 0.000001  # days: about 86 ms, so the run passes it
    monkeypatch.setenv("HARNESS_RETENTION_DAYS", json.dumps({"acme": window}))
    [run] = Backend(api.database).retention.ended()
    await asyncio.sleep(max(0.0, run.ended_at + window * 86400 - time.time()) + 0.05)
    answered = await alice.post("/retention")
    assert answered.status_code == 200, answered.text
    assert answered.json() == {"status": "ok"}
    assert Backend(api.database).retention.get(*old) is not None
    assert holding(api.database, "SENT-route") == []
    assert (await api.anonymous().post("/retention")).status_code == 401
    assert [line.action for line in api.audit("acme")][-1] == "POST /retention"


async def test_retention_count_needs_the_configured_operator_principal(tmp_path):
    harness = service_harness(tmp_path, FILES, model(), tools=[note_tool()])
    keys = api_keys(harness.database)
    _, operator_key = keys.create("scheduler", "operations")
    _, tenant_key = keys.create("scheduler", "acme")
    app = create_app(
        harness,
        auth=Authenticator(keys=keys),
        retention_operators=[("operations", "scheduler")],
    )
    api = API(harness, app, None)
    try:
        operator = api.anonymous({"X-API-Key": operator_key})
        tenant = api.anonymous({"X-API-Key": tenant_key})
        full = await operator.post("/retention")
        generic = await tenant.post("/retention")
        assert full.status_code == generic.status_code == 200
        assert full.json() == {"status": "ok", "deleted": 0}
        assert generic.json() == {"status": "ok"}
    finally:
        await api.close()
        harness.close()


@BOTH
async def test_outbox_numbers_go_on_above_deleted_events(api_client):
    """The run deleted held the outbox's last numbers; new events never reuse
    them, so a UI tailing after them still gets every new event (C5)."""
    api = await api_client(FILES, model(), auth="header", tools=[note_tool()])
    alice = api.client("alice", "acme")
    old = await approved_run(api, alice, "SENT-last")
    stores = LangGraphStores(api.database)
    seen = len(stores.outbox.read(0))
    [run] = stores.retention.ended()
    assert retain(stores, now=run.ended_at + 1, windows={"acme": 0.00001}) == 1
    assert stores.outbox.read(0) == []
    assert stores.retention.get(*old) is not None
    seq = stores.outbox.append(json.dumps(["t", "r", "k"]), {"type": "RUN_STARTED"})
    assert seq == seen + 1


@BOTH
async def test_dry_run_lists_and_changes_nothing(
    api_client, fake_clock, monkeypatch, capsys
):
    api = await api_client(FILES, model(), auth="header", tools=[note_tool()])
    alice = api.client("alice", "acme")
    old = await approved_run(api, alice, "SENT-dry")
    before = database_text(api.database)
    fake_clock.days(8)
    assert just_retention(monkeypatch, api, fake_clock, "--dry-run") == 0
    out = capsys.readouterr().out
    assert f"{old[0]} {old[1]} tenant=acme" in out
    assert "1 run(s) past their window; nothing deleted" in out
    assert database_text(api.database) == before
    assert due(Backend(api.database), now=fake_clock(), windows={"acme": 9}) == []


def test_bad_windows_are_a_usage_error(tmp_path, monkeypatch, capsys):
    from agents.cli import USAGE_ERROR, retention

    monkeypatch.setenv("HARNESS_DATABASE", str(tmp_path / "h.sqlite"))
    for raw in ("[1]", "{", '{"acme": -1}', '{"acme": "7"}', '{"acme": true}'):
        monkeypatch.setenv("HARNESS_RETENTION_DAYS", raw)
        assert retention([]) == USAGE_ERROR
        assert "HARNESS_RETENTION_DAYS" in capsys.readouterr().err
    assert retention(["--now"]) == USAGE_ERROR
    monkeypatch.delenv("HARNESS_RETENTION_DAYS")
    assert retention([]) == 0  # an empty database: nothing to delete
    assert "deleted 0 run(s)" in capsys.readouterr().out


def test_parse_windows():
    assert parse_windows(None) == parse_windows("") == {}
    assert parse_windows('{"acme": 7, "globex": 0.5}') == {"acme": 7.0, "globex": 0.5}
    with pytest.raises(ValueError):
        parse_windows('{"acme": 0}')


@BOTH
def test_every_table_is_deleted_or_kept(tmp_path, tmp_stores):
    """A store that adds a table lists it in contract/retention.py: deleted per
    run, per thread, or kept. Tables with a run_id need an explicit exception
    to per-run deletion."""
    database = tmp_stores.database if tmp_stores.backend == "postgres" else None
    stores = LangGraphStores(database or tmp_path / "all.sqlite")
    stores.retention  # noqa: B018 - opening one store migrates every table
    stores.checkpoints.forget("nobody")  # and LangGraph's, made on first use
    found = tables(stores.database)
    per_run = set(RUN_TABLES)
    listed = per_run | set(THREAD_TABLES) | set(KEYED_TABLES) | set(KEPT_TABLES)
    assert set(found) - CHECKPOINTER <= listed, set(found) - CHECKPOINTER - listed
    with_run = {t for t, columns in found.items() if "run_id" in dict(columns)}
    # Start keys name runs and must survive a repeat trigger after expiry.
    kept = {"audit", "langgraph_runs", "retention_stubs", "run_leases", "start_keys"}
    assert with_run - CHECKPOINTER - kept <= per_run | set(KEYED_TABLES)
    assert per_run <= with_run
