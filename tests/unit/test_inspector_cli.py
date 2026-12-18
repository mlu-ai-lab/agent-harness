"""The inspector's reading rules, `just inspect` and `just fork` from the shell,
and the fork route, beyond U69 and U70 (S8, #51, ADR 0122)."""

import json

import pytest

from agents.cli import fork, inspect
from agents.inspector import _ledger_status, _status
from agents.tools import tool
from contract.ledger import LedgerEntry, LedgerRecord
from contract.outbox import StoredEvent
from kernel.effects import EffectResult
from tests.server import database_text
from tests.support import ScriptedModel, final, response


@tool
def look(topic: str) -> str:
    """Look a topic up."""
    return f"{topic}: steady"


LEAD = "---\ndescription: Looks\ntools: [look]\n---\nLook it up.\n"


def script(answer="done"):
    return {
        ("llm:0",): response(calls=[("c0", "look", {"topic": "signups"})]),
        ("llm:1",): final(answer),
    }


# ---- reading rules ------------------------------------------------------------


def record(status, error_kind=None):
    result = None
    if status == "done":
        result = EffectResult(effect_id="tool:0.0", error_kind=error_kind, error="e")
    return LedgerRecord(
        path=("tool:0.0",),
        tool="send",
        entry=LedgerEntry(status=status, result=result),
    )


@pytest.mark.parametrize(
    ("entry", "shown"),
    [
        (record("started"), "unknown_outcome"),  # may have run: reconcile
        (record("done"), "done"),
        (record("done", "permanent"), "unknown_outcome"),  # as side_effects reads it
        (record("done", "invalid_args"), "invalid_args"),  # never reached the tool
    ],
)
def test_a_writes_ledger_status_reads_as_the_side_effects_rule(entry, shown):
    assert _ledger_status(entry) == shown


def event(**fields):
    return StoredEvent(seq=1, run_id="r", event=fields)


@pytest.mark.parametrize(
    ("last", "status"),
    [
        (None, "unknown"),
        (event(type="RUN_STARTED"), "running"),  # running, or killed mid-segment
        (event(type="RUN_FINISHED", outcome={"type": "interrupt"}), "paused"),
        (event(type="RUN_FINISHED", result={"status": "stopped"}), "stopped"),
        (event(type="RUN_FINISHED", outcome={"type": "success"}), "done"),
    ],
)
def test_a_runs_status_reads_as_the_run_api_reads_it(last, status):
    assert _status(last) == status


# ---- the shell ----------------------------------------------------------------


@pytest.fixture
def folder(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("HARNESS_DATABASE", raising=False)
    (tmp_path / "agents").mkdir()
    (tmp_path / "agents" / "lead.md").write_text(LEAD)
    return tmp_path


async def ran(folder, runtime="plain"):
    from agents.harness import Harness

    harness = Harness.from_dir(
        folder / "agents", model=ScriptedModel(script()), tools=[look], runtime=runtime
    )
    return await harness.run("lead", "Look", thread="orig")


def test_inspect_needs_a_database_that_is_there(folder, capsys):
    assert inspect(["orig"]) == 1
    assert "no database" in capsys.readouterr().err
    assert not (folder / ".harness").exists()  # inspecting created nothing


def test_inspect_never_migrates_a_database_behind_the_code(folder, capsys):
    """Opening a store migrates; inspecting an older database would be a write."""
    from contract.sqlite import connect, migrations

    path = folder / ".harness" / "harness.sqlite"
    db = connect(path)
    try:
        for change in migrations()[:5]:
            db.execute(change.sql)
    finally:
        db.close()
    before = path.read_bytes()
    assert inspect(["orig"]) == 1
    assert "behind" in capsys.readouterr().err
    assert path.read_bytes() == before


async def test_inspect_says_so_for_a_thread_with_no_runs(folder, capsys):
    await ran(folder)
    assert inspect(["nobody"]) == 1
    assert "no runs" in capsys.readouterr().err


async def test_inspect_lists_a_question_with_who_answered_it_and_when(folder, capsys):
    """A question (F9) goes in `questions`, not `approvals`."""
    from agents.harness import Harness
    from kernel.effects import Choice

    (folder / "agents" / "asker.md").write_text(
        "---\ndescription: Asks\nask_user: true\n---\nAsk.\n"
    )
    asked = {"question": "What should the report be called?"}
    model = ScriptedModel(
        {
            ("llm:0",): response(calls=[("c0", "ask_user", asked)]),
            ("llm:1",): final("named"),
        }
    )
    harness = Harness.from_dir(
        folder / "agents", model=model, tools=[look], runtime="langgraph"
    )
    paused = await harness.run("asker", "Name it", thread="q")
    [question] = paused.requests
    await harness.resume("q", {question.question_id: Choice(text="Q3", answerer="Mi")})

    capsys.readouterr()
    assert inspect(["q", "--json"]) == 0
    [run] = json.loads(capsys.readouterr().out)["runs"]
    assert run["approvals"] == []
    [shown] = run["questions"]
    assert (shown["id"], shown["text"]) == (question.question_id, asked["question"])
    assert (shown["answer"], shown["answerer"]) == ("Q3", "Mi")
    assert shown["requested_at"] <= shown["answered_at"]
    assert inspect(["q"]) == 0
    assert "answered 'Q3' by Mi" in capsys.readouterr().out


def test_inspect_and_fork_usage_errors_are_64(folder, capsys):
    assert inspect([]) == 64
    assert inspect(["a", "b"]) == 64
    assert fork(["orig"]) == 64  # --from is required
    assert fork(["orig", "--from", "two"]) == 64
    assert inspect(["--help"]) == 0 and fork(["--help"]) == 0


async def test_fork_refuses_what_it_cant_fork(folder, capsys, monkeypatch):
    await ran(folder)
    model = ScriptedModel(script())
    plain = ["--runtime", "plain", "--tools", __name__]
    assert fork(["orig", "--from", "0", *plain], model=model) == 1
    assert "from_step" in capsys.readouterr().err
    assert fork(["nobody", "--from", "1", *plain], model=model) == 1
    assert "no recorded run" in capsys.readouterr().err
    monkeypatch.setenv("HARNESS_DATABASE", str(folder / "other.sqlite"))
    assert fork(["orig", "--from", "1", *plain], model=model) == 1
    assert "no database" in capsys.readouterr().err
    assert model.requests == []


async def test_a_fork_shows_in_the_terminal_timeline_with_its_source(folder, capsys):
    original = await ran(folder)
    argv = ["orig", "--from", "1", "--json", "--runtime", "plain", "--tools", __name__]
    capsys.readouterr()
    assert fork(argv, model=ScriptedModel(script("again"))) == 0
    out = json.loads(capsys.readouterr().out)
    assert (out["status"], out["answer"]) == ("done", "again")
    assert inspect([out["thread_id"]]) == 0
    text = capsys.readouterr().out
    assert f"forked from thread orig, run {original.run_id}, step 1" in text
    assert out["run_id"] in text


@pytest.mark.parametrize("runtime", ["plain", "langgraph"])
async def test_fork_defaults_to_the_runtime_the_source_ran_on(folder, capsys, runtime):
    original = await ran(folder, runtime)
    capsys.readouterr()
    argv = ["orig", "--from", "1", "--json", "--tools", __name__]
    assert fork(argv, model=ScriptedModel(script("again"))) == 0
    out = json.loads(capsys.readouterr().out)
    assert (out["status"], out["answer"]) == ("done", "again")
    assert out["run_id"] != original.run_id


# ---- the route ----------------------------------------------------------------


async def test_the_fork_route_starts_the_fork_on_a_thread_of_the_callers_tenant(
    api_client,
):
    api = await api_client({"lead": LEAD}, ScriptedModel(script()), tools=[look])
    alice = api.client("alice", "acme")
    thread, run, _ = await api.start(alice, "lead", "Look")
    await api.wait(alice, thread, run, "done")

    forked = await alice.post(f"/threads/{thread}/fork", json={"from_step": 1})
    assert forked.status_code == 200, forked.text
    body = forked.json()
    assert body["thread_id"] != thread and body["run_id"] != run
    await api.wait(alice, body["thread_id"], body["run_id"], "done")
    inspected = (await alice.get(f"/threads/{body['thread_id']}/inspect")).json()
    assert inspected["runs"][0]["forked_from"] == {
        "thread_id": thread,
        "run_id": run,
        "from_step": 1,
    }
    bob = api.client("bob", "globex")
    assert (await bob.get(f"/threads/{body['thread_id']}/inspect")).status_code == 404
    [line] = [
        line for line in api.audit(tenant_id="acme") if line.action.endswith("/fork")
    ]
    assert line.thread_id == thread and line.detail == {
        "fork": {
            "thread_id": body["thread_id"],
            "from_step": 1,
            "run_id": body["run_id"],
        }
    }

    owned = database_text(api.database)["threads"]
    bad = await alice.post(f"/threads/{thread}/fork", json={"from_step": 5})
    assert bad.status_code == 422, bad.text
    assert database_text(api.database)["threads"] == owned  # no orphan thread
