"""U69 and U70 (M2b, #51): the run inspector and fork from step k (S8, E2, K11).

Runs go through the Harness and markdown agent files in a fresh folder, with a
scripted model. `just inspect` and `just fork` are `agents.cli.inspect(argv)`
and `agents.cli.fork(argv, model=...)`, run in this process from that folder:
they read the stores at HARNESS_DATABASE, or ./.harness/harness.sqlite as the
Harness here writes them, and `just fork` builds the agents in ./agents with the
`@tool` functions of `--tools` modules, as `just run` does (ADR 0099).

The inspector's JSON, per thread: `thread_id`, and `runs`, each with `run_id`,
`agent`, `status`, `context`, `trace_id`, `forked_from`, `stamps` (agent path and
version stamp), `steps` (effect path, status, attempts), `tool_calls` (path,
tool, arguments hash, ledger status), `costs` (`usage`, `lost_calls`),
`approvals` and `questions` (who and when), and `unknown_outcomes`. A step k is
the root agent's k-th turn, counted from 1: one model call and the batch it
asked for (ADR 0099).
"""

import json
import os
import sqlite3
from pathlib import Path

import pytest

from agents.harness import Harness
from agents.tools import tool
from kernel.approval import args_hash
from kernel.context import RunContext
from kernel.effects import ToolFailure, Usage
from kernel.ports import Finished, Paused, ToolContext
from kernel.version import VersionStamp
from tests.server import database_text
from tests.support import (
    FakeService,
    ScriptedModel,
    backends,
    final,
    response,
    stub_xfail,
)

ALICE = RunContext(user_id="alice", tenant_id="acme")
SERVICE = "INSPECTOR_SERVICE"  # the fake service's file, for the tools below
CONTEXTS = "INSPECTOR_CONTEXTS"  # where `send` notes each call's run context


@tool
def lookup(topic: str) -> str:
    """Look a topic up."""
    return f"{topic}: steady"


@tool(risk="write", idempotent=True)
def send(text: str, ctx: ToolContext) -> str:
    """Send a text."""
    with Path(os.environ[CONTEXTS]).open("a") as notes:
        notes.write(ctx.run_context.model_dump_json() + "\n")
    return FakeService(Path(os.environ[SERVICE])).commit(ctx.idempotency_key, text)


@tool(risk="write", approval=True)
def send_gated(text: str) -> str:
    """Send a text, once a human approves."""
    return "sent " + text


@tool(risk="write")
def flaky(text: str) -> str:
    """Send a text; the connection drops after sending."""
    raise ToolFailure("unknown_outcome", "the connection dropped after sending")


HELPER = "---\ndescription: Checks data\ntools: [lookup]\n---\nCheck the data.\n"


def write_agents(folder, files):
    agents = folder / "agents"
    agents.mkdir(exist_ok=True)
    for name, text in files.items():
        (agents / f"{name}.md").write_text(text)
    return agents


def all_rows(database):
    """Every row of every table in a SQLite file, as sorted text per table."""
    with sqlite3.connect(database) as db:
        tables = [
            name
            for (name,) in db.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name"
            )
        ]
        return {
            table: sorted(repr(row) for row in db.execute(f'SELECT * FROM "{table}"'))
            for table in tables
        }


def inspected(capsys, thread):
    from agents.cli import inspect

    capsys.readouterr()
    assert inspect([thread, "--json"]) == 0
    return json.loads(capsys.readouterr().out)


def by_tool(run, name):
    return [call for call in run["tool_calls"] if call["tool"] == name]


# ---- U69 ----------------------------------------------------------------------

INSPECTED = {
    "lead": (
        "---\ndescription: Investigates\ntools: [lookup, send_gated, flaky]\n"
        "delegates: [helper]\n---\nInvestigate.\n"
    ),
    "helper": HELPER,
}
INSPECTED_SCRIPT = {
    ("llm:0",): response(
        calls=[
            ("call_0", "lookup", {"topic": "signups"}),
            ("call_1", "ask_helper", {"task": "check the data"}),
        ]
    ),
    ("agent:0.1", "llm:0"): response(calls=[("call_0", "lookup", {"topic": "dq"})]),
    ("agent:0.1", "llm:1"): final("data fresh"),
    ("llm:1",): response(calls=[("call_0", "send_gated", {"text": "pause"})]),
    ("llm:2",): response(calls=[("call_0", "flaky", {"text": "x"})]),
    ("llm:3",): final("inspected"),
}


@stub_xfail("#51")
async def test_U69_the_inspector_shows_a_threads_timeline_and_changes_nothing(
    tmp_path, monkeypatch, capsys, span_exporter
):
    from ports.otel import OpenTelemetryObserver

    harness = Harness.from_dir(
        write_agents(tmp_path, INSPECTED),
        model=ScriptedModel(INSPECTED_SCRIPT),
        tools=[lookup, send_gated, flaky],
        runtime="langgraph",
        home=tmp_path / "store",
        observers=[OpenTelemetryObserver(span_exporter.provider)],
    )
    paused = await harness.run("lead", "Investigate", thread="t", context=ALICE)
    assert isinstance(paused, Paused)
    [request] = paused.requests
    done = await harness.resume(
        "t", {request.approval_id: harness.approve(request, "Mi")}
    )
    assert isinstance(done, Finished) and done.result.answer == "inspected"
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HARNESS_DATABASE", str(harness.database))
    before = all_rows(harness.database)

    out = inspected(capsys, "t")
    assert out["thread_id"] == "t"
    [run] = out["runs"]
    assert (run["run_id"], run["agent"], run["status"]) == (done.run_id, "lead", "done")
    assert RunContext.model_validate(run["context"]) == ALICE
    assert run["forked_from"] is None

    steps = {tuple(step["path"]): step for step in run["steps"]}
    assert {
        ("llm:0",),
        ("tool:0.0",),
        ("agent:0.1",),
        ("agent:0.1", "llm:0"),
        ("agent:0.1", "tool:0.0"),
        ("agent:0.1", "llm:1"),
        ("llm:1",),
        ("tool:1.0",),
        ("llm:2",),
        ("tool:2.0",),
        ("llm:3",),
    } <= set(steps)  # the sub-agent's steps too
    assert all(step["attempts"] == 1 and step["status"] for step in steps.values())

    [gated] = by_tool(run, "send_gated")
    assert gated["path"] == ["tool:1.0"]
    assert gated["args_hash"] == args_hash("send_gated", {"text": "pause"})
    assert gated["ledger"] == "done"
    [dropped] = by_tool(run, "flaky")
    assert dropped["ledger"] == "unknown_outcome"
    assert {call["ledger"] for call in by_tool(run, "lookup")} == {None}  # reads
    assert len(by_tool(run, "lookup")) == 2

    assert Usage.model_validate(run["costs"]["usage"]) == done.result.usage
    assert Usage.model_validate(run["costs"]["lost_calls"]) == Usage()

    [approval] = run["approvals"]
    assert approval["id"] == request.approval_id
    assert (approval["tool"], approval["approved"], approval["approver"]) == (
        "send_gated",
        True,
        "Mi",
    )
    assert approval["args_hash"] == request.args_hash
    assert approval["requested_at"] <= approval["decided_at"]
    assert run["questions"] == []

    stamps = {
        tuple(s["path"]): VersionStamp.model_validate(s["stamp"]) for s in run["stamps"]
    }
    assert stamps[()].agent == "lead"
    assert stamps[("agent:0.1",)].agent == "helper"

    [trace_id] = {span["trace_id"] for span in span_exporter.spans()}
    assert run["trace_id"] == trace_id

    assert [(u["path"], u["tool"]) for u in run["unknown_outcomes"]] == [
        (["tool:2.0"], "flaky")
    ]

    from agents.cli import inspect

    assert inspect(["t"]) == 0  # the terminal form
    text = capsys.readouterr().out
    assert done.run_id in text and "unknown_outcome" in text and "flaky" in text
    assert all_rows(harness.database) == before  # inspecting changed no row


# ---- U70 ----------------------------------------------------------------------

FORKED = {
    "lead": (
        "---\ndescription: Sends\ntools: [lookup, send]\ndelegates: [helper]\n"
        "---\nCheck, then send twice.\n"
    ),
    "helper": HELPER,
}


def fork_script(answer):
    return {
        ("llm:0",): response(calls=[("call_0", "ask_helper", {"task": "check"})]),
        ("agent:0.0", "llm:0"): response(calls=[("call_0", "lookup", {"topic": "dq"})]),
        ("agent:0.0", "llm:1"): final("fresh"),
        ("llm:1",): response(calls=[("call_0", "send", {"text": "first"})]),
        ("llm:2",): response(calls=[("call_0", "send", {"text": "second"})]),
        ("llm:3",): final(answer),
    }


@stub_xfail("#51")
@pytest.mark.parametrize("runtime", ["plain", "langgraph"])
async def test_U70_a_fork_reuses_the_first_k_steps_and_runs_the_rest_live(
    tmp_path, monkeypatch, capsys, runtime
):
    from agents.cli import fork

    service = FakeService(tmp_path / "service.sqlite")
    notes = tmp_path / "contexts.jsonl"
    monkeypatch.setenv(SERVICE, str(service.path))
    monkeypatch.setenv(CONTEXTS, str(notes))
    monkeypatch.delenv("HARNESS_DATABASE", raising=False)
    monkeypatch.chdir(tmp_path)  # the Harness writes ./.harness, as `just run` does
    harness = Harness.from_dir(
        write_agents(tmp_path, FORKED),
        model=ScriptedModel(fork_script("done v1")),
        tools=[lookup, send],
        runtime=runtime,
    )
    original = await harness.run("lead", "Check and send", thread="orig", context=ALICE)
    assert isinstance(original, Finished) and original.result.answer == "done v1"
    sent = service.calls()
    assert len(sent) == 2
    before = all_rows(harness.database)
    stamp_before = inspected(capsys, "orig")["runs"][0]["stamps"]

    # The current code: the lead's prompt and its last answer have changed.
    write_agents(tmp_path, {"lead": FORKED["lead"] + "Say which version you are.\n"})
    model = ScriptedModel(fork_script("done v2"))
    argv = ["orig", "--from", "2", "--json", "--runtime", runtime]
    capsys.readouterr()
    code = fork([*argv, "--tools", __name__], model=model)
    out = json.loads(capsys.readouterr().out)
    assert (code, out["status"], out["answer"]) == (0, "done", "done v2")
    assert out["thread_id"] != "orig" and out["run_id"] != original.run_id

    # Turns 1 and 2, the helper's included, came from the saved steps or the
    # recording; turns 3 and 4 ran live.
    assert [r.path for r in model.requests] == [("llm:2",), ("llm:3",)]
    after = service.calls()
    assert after[:2] == sent and len(after) == 3  # "first" never ran again
    assert after[2] not in sent  # a new run scope, so a new ledger key
    assert [c for _, c in service.actions()].count("second") == 2
    contexts = [
        RunContext.model_validate_json(line) for line in notes.read_text().splitlines()
    ]
    assert contexts[-1] == ALICE  # the same run context

    # The original thread is unchanged: every row it had is still there as it was.
    now = all_rows(harness.database)
    for table, rows in before.items():
        assert set(rows) <= set(now[table]), table
    [forked] = inspected(capsys, out["thread_id"])["runs"]
    assert forked["forked_from"] == {
        "thread_id": "orig",
        "run_id": original.run_id,
        "from_step": 2,
    }
    root = {tuple(s["path"]): s["stamp"] for s in forked["stamps"]}[()]
    old_root = {tuple(s["path"]): s["stamp"] for s in stamp_before}[()]
    assert root["prompt_hash"] != old_root["prompt_hash"]  # a new version stamp
    assert inspected(capsys, "orig")["runs"][0]["stamps"] == stamp_before


ROUTED = {"lead": "---\ndescription: Looks up\ntools: [lookup]\n---\nLook it up.\n"}


@stub_xfail("#51")
@pytest.mark.parametrize("tmp_stores", backends(None), indirect=True)
async def test_U69_the_inspect_route_gives_the_same_json(
    api_client, monkeypatch, capsys
):
    model = ScriptedModel(
        {
            ("llm:0",): response(calls=[("call_0", "lookup", {"topic": "signups"})]),
            ("llm:1",): final("looked up"),
        }
    )
    api = await api_client(ROUTED, model, auth="header", tools=[lookup])
    alice = api.client("alice", "acme")
    thread, run, _ = await api.start(alice, "lead", "Look signups up")
    await api.wait(alice, thread, run, "done")
    before = database_text(api.database)
    routed = await alice.get(f"/threads/{thread}/inspect")
    assert routed.status_code == 200, routed.text
    monkeypatch.setenv("HARNESS_DATABASE", str(api.database))
    assert routed.json() == inspected(capsys, thread)
    assert [r["run_id"] for r in routed.json()["runs"]] == [run]
    other = await api.client("bob", "globex").get(f"/threads/{thread}/inspect")
    assert other.status_code == 404  # another tenant's thread
    after = database_text(api.database)
    audit = {table for table in after if before.get(table) != after[table]}
    assert audit <= {name for name in after if "audit" in name}  # only audit lines
