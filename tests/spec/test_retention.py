"""U71 (M2b, #128): the retention job keeps a stub per run past its window (S9, C1).

Runs go through `api_client` on both backends, so every store a run as a
service fills is filled: checkpoints, ledger, approvals, outbox, pins, attempts,
call marks, recordings, the inbox (a follow-up) and feedback (a comment). Each
run's task carries a sentinel the scripted model echoes into its tool call and
its answer, so "the contents are gone" is "no row of any table holds the
sentinel" (`database_text`). `just retention` is `agents.cli.retention(argv,
clock=fake_clock)` on HARNESS_DATABASE, with windows from HARNESS_RETENTION_DAYS
(ADR 0099); the fake clock starts at the real time and is moved on by days.
"""

import json
import re
from contextlib import suppress
from decimal import Decimal

import pytest

from contract.ledger import LedgerExtension
from kernel.effects import ToolCall, ToolFailure, ToolSpec
from kernel.ids import RunScope, idempotency_key
from kernel.ports import ToolContext
from runtimes.wiring import Backend
from tests.server import database_text
from tests.support import PRICE, backends, final, response, stub_xfail

pytestmark = [
    pytest.mark.parametrize("tmp_stores", backends(None), indirect=True),
    stub_xfail("#128"),
]

FILES = {"lead": "---\ndescription: Notes\ntools: [note]\n---\nNote the task.\n"}
SENTINEL = re.compile(r"SENT-[a-z]+")


def note_tool():
    from agents.tools import tool

    @tool(risk="write", approval=True)
    def note(text: str) -> str:
        """Note a text."""
        return "noted " + text

    return note


class EchoScript(dict):
    """llm:0 notes the task's sentinel; every later call answers with it."""

    def __missing__(self, path):
        def answer(request):
            [word] = set(SENTINEL.findall(json.dumps(request.messages)))
            if path == ("llm:0",):
                return response(calls=[("call_0", "note", {"text": word})])
            return final(f"{word} noted")

        return answer


def model():
    from tests.support import ScriptedModel

    return ScriptedModel(EchoScript())


def interrupts(events):
    finished = [e for e in events if e.event == "RUN_FINISHED"]
    return finished[-1].data["outcome"]["interrupts"]


async def noted_run(api, client, sentinel, *, finish=True):
    """A run that pauses on `note`, gets a follow-up, is approved, ends and gets
    feedback; with `finish=False` it stays paused."""
    thread, run, _ = await api.start(client, "lead", f"Note {sentinel}")
    await api.wait(client, thread, run, "paused")
    if not finish:
        return thread, run
    sent = await client.post(
        f"/threads/{thread}/runs/{run}/input",
        json={"message": f"{sentinel} follow-up", "kind": "follow_up"},
    )
    assert sent.status_code == 200, sent.text
    [asked] = interrupts(await api.stream(client, thread, run))
    decision = {"approved": True, "args_hash": asked["metadata"]["args_hash"]}
    resumed = await client.post(
        f"/threads/{thread}/runs/{run}/resume",
        json={"answers": {asked["id"]: decision | {"approver": "alice"}}},
    )
    assert resumed.status_code == 200, resumed.text
    await api.wait(client, thread, run, "done")
    given = await client.post(
        f"/threads/{thread}/runs/{run}/feedback",
        json={"rating": 1, "labels": ["useful"], "comment": f"{sentinel} comment"},
    )
    assert given.status_code == 200, given.text
    return thread, run


def holding(database, sentinel):
    return sorted(t for t, text in database_text(database).items() if sentinel in text)


def retention(monkeypatch, api, clock, *argv):
    from agents.cli import retention as just_retention

    monkeypatch.setenv("HARNESS_DATABASE", str(api.database))
    monkeypatch.setenv("HARNESS_RETENTION_DAYS", json.dumps({"acme": 7}))
    return just_retention(list(argv), clock=clock)


async def test_U71_retention_deletes_old_runs_and_keeps_a_stub(
    api_client, fake_clock, monkeypatch
):
    scripted = model()
    api = await api_client(FILES, scripted, auth="header", tools=[note_tool()])
    alice, bob = api.client("alice", "acme"), api.client("bob", "globex")
    old = await noted_run(api, alice, "SENT-acme")
    theirs = await noted_run(api, bob, "SENT-globex")
    paused = await noted_run(api, alice, "SENT-paused", finish=False)
    calls = sum("SENT-acme" in json.dumps(r.messages) for r in scripted.requests)
    database = api.database
    audit = [line for line in api.audit("acme") if line.thread_id == old[0]]
    assert audit and holding(database, "SENT-acme")  # every store has its content

    fake_clock.days(8)  # past acme's 7 days, inside globex's default 30
    assert retention(monkeypatch, api, fake_clock, "--dry-run") == 0
    assert holding(database, "SENT-acme")  # a dry run deletes nothing
    assert retention(monkeypatch, api, fake_clock) == 0

    assert holding(database, "SENT-acme") == []  # gone from every store
    marks = database_text(database).get("model_call_marks", "")
    assert old[0] not in marks and old[1] not in marks  # call marks too
    assert Backend(database).recordings.run(old[1]) == []
    stub = Backend(database).retention.get(*old)
    assert stub is not None
    assert (stub.thread_id, stub.run_id, stub.tenant_id) == (*old, "acme")
    key = idempotency_key(RunScope(thread_id=old[0], run_id=old[1], path=("tool:0.0",)))
    assert stub.ledger_keys == [key]
    assert Decimal(str(stub.cost_usd)) == PRICE * calls
    assert stub.ended_at <= fake_clock()
    # The audit lines stay.
    assert [line for line in api.audit("acme") if line.thread_id == old[0]] == audit

    # Inside their window, paused, or another tenant's: untouched.
    assert holding(database, "SENT-globex") and holding(database, "SENT-paused")
    assert Backend(database).retention.get(*theirs) is None
    assert Backend(database).retention.get(*paused) is None
    assert [r["status"] for r in await api.runs(alice, paused[0])] == ["paused"]

    # A retried call with a stubbed key still never runs its side effect (C1).
    ran = []

    class Counted:
        async def run(self, call, ctx):
            ran.append(call)
            return "noted again"

    spec = ToolSpec(
        name="note",
        description="Note a text.",
        input_schema={"type": "object", "properties": {"text": {"type": "string"}}},
        risk="write",
        requires_approval=True,
    )
    tools = LedgerExtension(Backend(database).ledger).wrap_tools(Counted())
    ctx = ToolContext(
        scope=RunScope(thread_id=old[0], run_id=old[1], path=("tool:0.0",)),
        idempotency_key=key,
        attempt=2,
        spec=spec,
    )
    with suppress(ToolFailure):  # unknown_outcome: the key is spent
        await tools.run(ToolCall(id="call_0", name="note", args={"text": "x"}), ctx)
    assert ran == []

    # Running it again changes nothing.
    before = database_text(database)
    assert retention(monkeypatch, api, fake_clock) == 0
    assert database_text(database) == before

    fake_clock.days(23)  # 31 days on: globex's window has passed too
    assert retention(monkeypatch, api, fake_clock) == 0
    assert holding(database, "SENT-globex") == []
    assert Backend(database).retention.get(*theirs) is not None
    assert holding(database, "SENT-paused")  # a paused run never ended
