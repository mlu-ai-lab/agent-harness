"""Ticket #97 (R1, ADR 0046, ADR 0057): the LangGraph host and the Harness on Postgres.

Each test runs in a fresh schema on TEST_DATABASE_URL and skips without it.
"""

import asyncio
import threading
from collections import Counter

import psycopg
import pytest
from psycopg import sql

from agents.harness import Harness
from agents.tools import tool
from contract.approvals import ApprovalsExtension
from features.skills import SkillSource
from kernel.agent import Registry, make_agent
from kernel.ports import Finished, Paused
from ports.jsonschema import JsonSchemaValidator
from ports.postgres import PostgresApprovalStore, PostgresThreadHold
from ports.replay import ReplayReport
from runtimes.langgraph import LangGraphHost, ThreadBusy
from tests.support import (
    RaisingModel,
    ScriptBrain,
    ScriptedModel,
    Tools,
    approve,
    call,
    postgres_schema,
    response,
    spec,
    with_search_path,
    write_skill,
)

GATED = spec(requires_approval=True)


@pytest.fixture
def url():
    with postgres_schema() as url:
        yield url


def make_host(url, brains, **options):
    approvals = ApprovalsExtension(PostgresApprovalStore(url))
    agents = [make_agent(b, extensions=[approvals]) for b in brains]
    options.setdefault("model", ScriptedModel({}))
    options.setdefault("tools", Tools())
    return LangGraphHost(
        Registry(agents={a.brain.name: a for a in agents}, run_step_budget=50),
        validator=JsonSchemaValidator(),
        database=url,
        **options,
    )


def row_counts(url):
    """Rows in every table of the URL's schema, by table."""
    with psycopg.connect(url) as db:
        tables = [
            name
            for (name,) in db.execute(
                "SELECT table_name FROM information_schema.tables"
                " WHERE table_schema = current_schema()"
            )
        ]
        counts = {}
        for table in tables:
            query = sql.SQL("SELECT count(*) FROM {}").format(sql.Identifier(table))
            [(counts[table],)] = db.execute(query).fetchall()
        return counts


async def test_a_paused_run_resumes_on_a_new_host_with_everything_on_postgres(
    tmp_path, url
):
    brain = ScriptBrain([[call()]], tools=[GATED])
    paused = await make_host(url, [brain]).start("t", "test", "task")
    assert isinstance(paused, Paused)
    [request] = paused.requests
    again = make_host(url, [ScriptBrain([[call()]], tools=[GATED])])  # a new process
    done = await again.resume("t", {request.approval_id: approve(request)})
    assert isinstance(done, Finished) and done.result.status == "done"
    assert done.run_id == paused.run_id
    counts = row_counts(url)
    for table in (
        "checkpoints",
        "checkpoint_writes",
        "langgraph_runs",
        "langgraph_stamps",
        "langgraph_segments",
        "approvals",
    ):
        assert counts[table] > 0, table
    assert list(tmp_path.iterdir()) == []  # no SQLite file, no lock folder


async def test_a_second_call_on_a_running_thread_is_refused_on_postgres(url):
    entered, release = asyncio.Event(), asyncio.Event()
    live, most = Counter(), Counter()

    class Blocking(Tools):
        async def run(self, call, ctx):
            thread = ctx.scope.thread_id
            live[thread] += 1
            most[thread] = max(most[thread], live[thread])
            if thread == "t" and not release.is_set():
                entered.set()
                await release.wait()
            live[thread] -= 1
            return "ok"

    def build():
        return make_host(
            url, [ScriptBrain([[call()]], tools=[spec()])], tools=Blocking()
        )

    first = asyncio.create_task(build().start("t", "test", "task"))
    await asyncio.wait_for(entered.wait(), 30)
    other = build()  # its own connections, as another process has
    with pytest.raises(ThreadBusy):
        await other.start("t", "test", "task")
    with pytest.raises(ThreadBusy):
        await other.resume("t", {})
    assert isinstance(await other.start("u", "test", "task"), Finished)
    release.set()
    assert isinstance(await first, Finished)
    assert most == Counter({"t": 1, "u": 1})
    # The holder returned, so the thread is free for its next run.
    assert isinstance(await other.start("t", "test", "again"), Finished)


def test_hosts_opened_at_once_on_a_new_schema_all_open(url):
    errors: list[BaseException] = []

    def open_host():
        try:
            make_host(url, [ScriptBrain([[call()]], tools=[spec()])])
        except BaseException as error:
            errors.append(error)

    threads = [threading.Thread(target=open_host) for _ in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == []


def test_a_released_thread_is_free_at_once_on_postgres(url):
    # Closing a connection doesn't wait for the server to drop its locks, so
    # the hold unlocks before it closes; the next execution never sees it.
    first, second = PostgresThreadHold(url), PostgresThreadHold(url)
    for _ in range(50):
        with first.hold("t"):
            pass
        with second.hold("t"):
            pass


def test_a_url_whose_schema_is_missing_is_refused(url):
    missing = with_search_path(url, "no_such_schema")
    with (
        pytest.raises(ValueError, match="search_path"),
        PostgresThreadHold(missing).hold("t"),
    ):
        pass


LEAD = """---
description: Publishes reports
model: model-a
tools: [publish]
skills: [funnel]
---
You publish reports.
"""
SCRIPT = {
    ("llm:0",): response(calls=[("c0", "read_skill", {"name": "funnel"})]),
    ("llm:1",): response(calls=[("c1", "publish", {"text": "Signups fell."})]),
    ("llm:2",): response(calls=[("c2", "final_answer", {"answer": "Reported."})]),
}


def publishing(live=True):
    @tool(risk="write", approval=True)
    def publish(text: str) -> str:
        """Publish a report."""
        assert live, "a replay never publishes"
        return "published"

    return [publish]


async def test_a_harness_on_postgres_keeps_every_store_and_checkpoint_there(
    tmp_path, url
):
    agents = tmp_path / "agents"
    agents.mkdir()
    (agents / "lead.md").write_text(LEAD)
    write_skill(tmp_path, body="Split by channel.")
    home = tmp_path / ".harness"
    options = {
        "skills": [SkillSource(path=tmp_path / "skills" / "trusted", trusted=True)],
        "home": home,
        "database": url,
    }

    def harness(model, tools):
        return Harness.from_dir(
            agents, model=model, tools=tools, runtime="langgraph", **options
        )

    paused = await harness(ScriptedModel(SCRIPT), publishing()).run("lead", "Report")
    assert isinstance(paused, Paused)
    [request] = paused.requests
    again = harness(ScriptedModel(SCRIPT), publishing())  # a new process
    done = await again.resume(
        paused, {request.approval_id: Harness.approve(request, "Mi")}
    )
    assert isinstance(done, Finished) and done.result.answer == "Reported."
    shown = again.explain()["database"]  # the URL, without its password
    assert shown.startswith("postgresql://harness:***@") and "search_path" in shown
    counts = row_counts(url)
    for table in (
        "ledger",
        "approvals",
        "pins",
        "attempts",
        "outbox",
        "recordings",
        "recorded_runs",
        "recorded_asks",
        "langgraph_runs",
        "langgraph_stamps",
        "langgraph_segments",
        "checkpoints",
    ):
        assert counts[table] > 0, table
    assert not (home / "harness.sqlite").exists()
    # The replay reads the skills the run pinned, from Postgres, not the edit.
    write_skill(tmp_path, "v2", body="Split by country.")
    replayer = Harness.from_dir(
        agents, model=RaisingModel(), tools=publishing(live=False), **options
    )
    assert await replayer.replay(done.run_id) == ReplayReport(
        result=done.result, first_divergence=None, live_calls=0
    )
