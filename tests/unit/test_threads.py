"""Issue #184 (ADR 0095): a thread's runs continue one transcript.

A run started on a thread whose last finished run ended `done` with the same
root agent continues that run's final state, through the brain's optional
`continue_thread`. In-process tests drive both hosts through `Harness`, on both
backends; crash tests run each call in a fresh process
(`tests/unit/thread_driver.py`) and kill it with `os._exit` at a label.
"""

import asyncio
import json
from collections import defaultdict
from types import SimpleNamespace
from typing import ClassVar

import pytest

from agents.cli import main
from agents.harness import Harness
from agents.messages import Msg, TextPart
from agents.toolloop import NUDGE, ToolLoopBrain, ToolLoopState
from agents.tools import tool
from contract.fence import ThreadBusy
from contract.version import started
from kernel.agent import make_agent
from kernel.brain import Pins, SkillPin
from kernel.context import RunContext
from kernel.effects import ToolSpec
from kernel.ports import Finished, Paused
from runtimes.plain import PlainHost
from tests.support import (
    ScriptBrain,
    ScriptedModel,
    Tools,
    backends,
    final,
    response,
    run_module,
    text,
)

BOTH = backends(None)
RUNTIMES = ["plain", "langgraph"]
SQLITE = SimpleNamespace(backend="sqlite")  # the harness's own home/harness.sqlite
MCP_TOOL = ToolSpec(name="lookup", description="Look up", input_schema={})


@tool(risk="write", approval=True)
def send(to: str) -> str:
    """Send a message."""
    return f"sent to {to}"


def asked(request) -> str:
    """The last thing the user asked in a model request, nudges aside."""
    users = [text(m) for m in request.messages if m["role"] == "user"]
    return next(t for t in reversed(users) if t != NUDGE)


def reply(request):
    """Answers `re <ask>`; an ask holding "fail" gets text only (the run fails
    once the nudge is spent), and "mail" calls `send` first."""
    ask = asked(request)
    if "fail" in ask:
        return response(text="hmm")
    if "mail" in ask and request.messages[-1]["role"] == "user":
        return response(calls=[("s", "send", {"to": "mi"})])
    if ask == "boom":
        raise RuntimeError("model port bug")
    return final(f"re {ask}")


def chat_model():
    return ScriptedModel(defaultdict(lambda: reply))


def agent_file(folder, name, body="You chat.", **meta):
    lines = [f"{k}: {v}" for k, v in {"description": f"The {name}", **meta}.items()]
    path = folder / f"{name}.md"
    path.write_text("---\n" + "\n".join(lines) + f"\n---\n{body}\n")
    return path


def harness(tmp_path, tmp_stores, runtime, model, **options):
    files = [agent_file(tmp_path, "chat"), agent_file(tmp_path, "other")]
    if "tools" in options:
        files.append(agent_file(tmp_path, "mailer", tools="[send]"))
    database = tmp_stores.database if tmp_stores.backend == "postgres" else None
    return Harness(
        files,
        model=model,
        runtime=runtime,
        home=tmp_path / "home",
        database=database,
        **options,
    )


def view(request) -> list[tuple[str, str]]:
    """A model request's transcript, after the system message: (role, text)."""
    system, *rest = request.messages
    assert system["role"] == "system"
    return [(m["role"], text(m)) for m in rest]


def turn(ask: str) -> list[tuple[str, str]]:
    """One done turn as the next run's transcript holds it."""
    return [("user", ask), ("assistant", ""), ("tool", "Final answer accepted.")]


# The transcript goes on -------------------------------------------------------


@pytest.mark.parametrize("runtime", RUNTIMES)
@pytest.mark.parametrize("tmp_stores", BOTH, indirect=True)
async def test_the_third_turn_sees_the_first_two(tmp_path, tmp_stores, runtime):
    model = chat_model()
    h = harness(tmp_path, tmp_stores, runtime, model)
    for ask in ("one", "two", "three"):
        status = await h.run("chat", ask, thread="t")
        assert isinstance(status, Finished)
        assert status.result.answer == f"re {ask}"
    assert view(model.requests[-1]) == [*turn("one"), *turn("two"), ("user", "three")]
    sent = json.dumps(model.requests[-1].messages)
    assert '"re one"' in sent and '"re two"' in sent  # the earlier answers too
    assert [r.path for r in model.requests] == [("llm:0",)] * 3  # ids are per run


@pytest.mark.parametrize("runtime", RUNTIMES)
async def test_another_thread_starts_fresh(tmp_path, runtime):
    model = chat_model()
    h = harness(tmp_path, SQLITE, runtime, model)
    await h.run("chat", "one", thread="a")
    await h.run("chat", "two", thread="b")
    assert view(model.requests[-1]) == [("user", "two")]


@pytest.mark.parametrize("runtime", RUNTIMES)
@pytest.mark.parametrize("tmp_stores", BOTH, indirect=True)
async def test_a_different_agent_on_the_thread_starts_fresh(
    tmp_path, tmp_stores, runtime
):
    model = chat_model()
    h = harness(tmp_path, tmp_stores, runtime, model)
    await h.run("chat", "one", thread="t")
    await h.run("other", "two", thread="t")
    assert view(model.requests[-1]) == [("user", "two")]
    # The thread's last finished run was the other agent's: chat starts fresh too.
    await h.run("chat", "three", thread="t")
    assert view(model.requests[-1]) == [("user", "three")]


@pytest.mark.parametrize("runtime", RUNTIMES)
async def test_a_run_that_is_not_done_ends_the_transcript(tmp_path, runtime):
    model = chat_model()
    h = harness(tmp_path, SQLITE, runtime, model)
    await h.run("chat", "one", thread="t")
    failed = await h.run("chat", "fail two", thread="t")
    assert isinstance(failed, Finished) and failed.result.status == "failed"
    # The failed run went on from turn one; the next run starts fresh.
    assert view(model.requests[1])[:3] == turn("one")
    await h.run("chat", "three", thread="t")
    assert view(model.requests[-1]) == [("user", "three")]


@pytest.mark.parametrize("runtime", RUNTIMES)
async def test_a_run_that_raised_ends_the_transcript(tmp_path, runtime):
    model = chat_model()
    h = harness(tmp_path, SQLITE, runtime, model)
    await h.run("chat", "one", thread="t")
    with pytest.raises(RuntimeError, match="model port bug"):
        await h.run("chat", "boom", thread="t")
    # The run that raised went on from turn one; the next run starts fresh.
    assert view(model.requests[1])[:3] == turn("one")
    await h.run("chat", "three", thread="t")
    assert view(model.requests[-1]) == [("user", "three")]


@pytest.mark.parametrize("runtime", RUNTIMES)
async def test_another_tenant_or_user_on_the_thread_starts_fresh(tmp_path, runtime):
    model = chat_model()
    h = harness(tmp_path, SQLITE, runtime, model)
    mi = RunContext(tenant_id="news", user_id="mi")
    await h.run("chat", "one", thread="t", context=mi)
    await h.run(
        "chat", "two", thread="t", context=mi.model_copy(update={"user_id": "jo"})
    )
    assert view(model.requests[-1]) == [("user", "two")]
    await h.run("chat", "three", thread="t", context=RunContext(user_id="jo"))
    assert view(model.requests[-1]) == [("user", "three")]  # another tenant
    await h.run("chat", "four", thread="t", context=RunContext(user_id="jo"))
    assert view(model.requests[-1]) == [*turn("three"), ("user", "four")]


async def test_a_brain_without_continue_thread_starts_every_run_fresh():
    brain = ScriptBrain(finish="ok")
    host = PlainHost(
        _registry(make_agent(brain)), model=ScriptedModel({}), tools=Tools()
    )
    await host.start("t", "test", "one")
    await host.start("t", "test", "two")
    assert [task for task, _ in brain.started] == ["one", "two"]


async def test_plain_host_keeps_threads_in_memory_only(tmp_path):
    """A PlainHost saves nothing (R2): its threads go on within the host, and a
    fresh Harness on the same home starts each thread fresh."""
    model = chat_model()
    await harness(tmp_path, SQLITE, "plain", model).run("chat", "one", thread="t")
    await harness(tmp_path, SQLITE, "plain", model).run("chat", "two", thread="t")
    assert view(model.requests[-1]) == [("user", "two")]


@pytest.mark.parametrize("entry", ["start", "fork"])
async def test_plain_host_refuses_a_second_run_on_an_active_thread(tmp_path, entry):
    entered, release = asyncio.Event(), asyncio.Event()

    class BlockingModel(ScriptedModel):
        async def complete(self, request):
            if asked(request) == "two":
                entered.set()
                await release.wait()
            return await super().complete(request)

    source = harness(tmp_path, SQLITE, "plain", chat_model())
    await source.run("chat", "source", thread="source")
    model = BlockingModel(defaultdict(lambda: reply))
    # With no sink, the database has no outbox rows for the active target.
    host = PlainHost(
        source.registry, model=model, tools=Tools(), database=source.database
    )
    await host.start("t", "chat", "one")
    first = asyncio.create_task(host.start("t", "chat", "two"))
    try:
        await asyncio.wait_for(entered.wait(), timeout=5)
        with pytest.raises(ThreadBusy, match="'t'"):
            if entry == "fork":
                await host.fork("source", from_step=1, into="t")
            else:
                await host.start("t", "chat", "overlap")
        await host.start("other", "chat", "independent")
    finally:
        release.set()
        await asyncio.gather(first, return_exceptions=True)

    assert isinstance(first.result(), Finished)
    third = await host.start("t", "chat", "three")
    assert isinstance(third, Finished) and third.result.answer == "re three"
    assert view(model.requests[-1]) == [*turn("one"), *turn("two"), ("user", "three")]


# Pauses, resumes and replays --------------------------------------------------


@pytest.mark.parametrize("tmp_stores", BOTH, indirect=True)
async def test_a_paused_second_turn_resumes_on_the_same_view(tmp_path, tmp_stores):
    model = chat_model()

    def build():
        return harness(tmp_path, tmp_stores, "langgraph", model, tools=[send])

    await build().run("mailer", "one", thread="t")
    paused = await build().run("mailer", "mail mi", thread="t")
    assert isinstance(paused, Paused)
    answers = {r.approval_id: Harness.approve(r, "mi") for r in paused.requests}
    done = await build().resume(paused, answers)  # a fresh process would do this
    assert isinstance(done, Finished) and done.result.answer == "re mail mi"
    before, after = model.requests[1], model.requests[2]
    assert view(before) == [*turn("one"), ("user", "mail mi")]
    assert view(after)[: len(view(before))] == view(before)
    await build().run("mailer", "three", thread="t")
    assert view(model.requests[-1])[:4] == [*turn("one"), ("user", "mail mi")]
    assert view(model.requests[-1])[-1] == ("user", "three")


@pytest.mark.parametrize("runtime", RUNTIMES)
@pytest.mark.parametrize("tmp_stores", BOTH, indirect=True)
async def test_a_continued_run_replays_on_its_recorded_start(
    tmp_path, tmp_stores, runtime
):
    model = chat_model()
    h = harness(tmp_path, tmp_stores, runtime, model)
    await h.run("chat", "one", thread="t")
    second = await h.run("chat", "two", thread="t")
    await h.run("chat", "three", thread="t")  # the thread has moved on since
    recorded = h._recordings.started(second.run_id)
    assert recorded is not None and recorded.previous is not None
    report = await h.replay(second.run_id)
    assert report.first_divergence is None and report.live_calls == 0
    assert report.result == second.result


async def test_a_first_turn_records_no_previous_state(tmp_path):
    h = harness(tmp_path, SQLITE, "plain", chat_model())
    first = await h.run("chat", "one", thread="t")
    recorded = h._recordings.started(first.run_id)
    assert recorded is not None and recorded.previous is None


# ToolLoopBrain's continuation and the kernel's start --------------------------


def test_tool_loop_continues_the_transcript_and_resets_the_run():
    brain = ToolLoopBrain("chat", "New prompt.", [], skills=(), mcp=("srv",))
    old = ToolLoopState(
        turn=3,
        prompt="Old prompt.",
        catalogue="old catalogue",
        mcp_tools=[],
        messages=[Msg(role="user", parts=[TextPart(text="one")])],
        answer="re one",
        invalid_answers=1,
        answer_error="bad",
        text_replies=1,
    )
    pins = Pins(mcp={"srv": [MCP_TOOL]})
    state = brain.continue_thread(old, "two", pins)
    fresh = brain.start("two", pins)
    # Everything but the transcript is this run's own, as `start` makes it.
    assert state.model_dump(exclude={"messages"}) == fresh.model_dump(
        exclude={"messages"}
    )
    assert state.messages == [*old.messages, *fresh.messages]
    assert old.messages == [Msg(role="user", parts=[TextPart(text="one")])]


def test_tool_loop_takes_this_runs_skill_catalogue():
    brain = ToolLoopBrain("chat", "P.", [], skills=("notes",))
    pin = SkillPin(
        name="notes", description="Notes", version="v2", trusted=True, files={}
    )
    old = ToolLoopState(catalogue="v1 catalogue", messages=[])
    state = brain.continue_thread(old, "two", Pins(skills={"notes": pin}))
    assert state.catalogue == brain.start("two", Pins(skills={"notes": pin})).catalogue


class Lifted(ScriptBrain):
    """Continues by appending; reads v1 states through an upgrade."""

    upgrades: ClassVar[dict] = {
        1: lambda s: {**s, "v": 2, "task": s["task"] + " (lifted)"}
    }

    class State(ScriptBrain.State):
        v: int = 2

    def continue_thread(self, previous, task, pins):
        return previous.model_copy(update={"task": f"{previous.task} | {task}"})


def test_started_continues_from_the_previous_state_lifted_to_this_version():
    agent = make_agent(Lifted())
    previous = {"v": 1, "turn": 4, "task": "one", "results": []}
    began = started(agent, "two", Pins(), previous)
    assert began.state["task"] == "one (lifted) | two"
    assert started(agent, "two", Pins()).state["task"] == "two"  # no previous


def test_started_starts_fresh_when_no_upgrade_reads_the_previous_state():
    agent = make_agent(Lifted())
    newer = {"v": 3, "turn": 4, "task": "one", "results": []}
    assert started(agent, "two", Pins(), newer).state["task"] == "two"


def test_started_ignores_previous_for_a_brain_without_continue_thread():
    brain = ScriptBrain()
    previous = {"v": 1, "turn": 4, "task": "one", "results": []}
    began = started(make_agent(brain), "two", Pins(), previous)
    assert began.state["task"] == "two" and began.state["turn"] == 0


# `just run --thread` -----------------------------------------------------------


def test_just_run_thread_continues_the_thread(tmp_path, monkeypatch, capsys):
    (tmp_path / "agents").mkdir()
    agent_file(tmp_path / "agents", "chat")
    monkeypatch.chdir(tmp_path)
    model = chat_model()
    assert main(["chat", "one", "--thread", "t1", "--json"], model=model) == 0
    first = json.loads(capsys.readouterr().out)
    assert main(["chat", "two", "--thread", "t1", "--json"], model=model) == 0
    second = json.loads(capsys.readouterr().out)
    assert first["thread_id"] == second["thread_id"] == "t1"
    assert second["answer"] == "re two"
    assert view(model.requests[-1]) == [*turn("one"), ("user", "two")]
    assert main(["chat", "three", "--json"], model=model) == 0  # a fresh thread
    assert json.loads(capsys.readouterr().out)["thread_id"] != "t1"
    assert view(model.requests[-1]) == [("user", "three")]


def test_just_run_thread_refuses_the_plain_runtime(tmp_path, monkeypatch, capsys):
    (tmp_path / "agents").mkdir()
    agent_file(tmp_path / "agents", "chat")
    monkeypatch.chdir(tmp_path)
    argv = ["chat", "one", "--thread", "t1", "--runtime", "plain"]
    assert main(argv, model=chat_model()) == 64
    assert "--thread needs the langgraph runtime" in capsys.readouterr().err
    assert main(["chat", "one", "--thread", ""], model=chat_model()) == 64
    assert "--thread needs an id" in capsys.readouterr().err


# Crash and resume during the second turn ----------------------------------------


def drive(folder, mode, arg="", database="", *, crash=None):
    return run_module(
        "tests.unit.thread_driver", folder, mode, arg, database, crash=crash
    )


def url(tmp_stores) -> str:
    """The driver's database: the Postgres URL, or "" for its own SQLite file."""
    return tmp_stores.database if tmp_stores.backend == "postgres" else ""


def requests(folder) -> list[list]:
    lines = (folder / "requests.jsonl").read_text().splitlines()
    return [json.loads(line)["messages"] for line in lines]


def three_turns(folder, crash=None, database=""):
    """Turns one to three on one thread, the second killed at `crash` and resumed."""
    db = database
    assert drive(folder, "start", "one", db)["status"]["result"]["status"] == "done"
    second = drive(folder, "start", "two", db, crash=crash)
    if crash is not None:
        assert second is None
        refused = drive(folder, "start", "three", db)
        assert refused["error"] == "RuntimeError"  # the killed run is resumed first
        second = drive(folder, "resume", "", db)
    assert second["status"]["result"]["answer"] == "re two"
    assert drive(folder, "start", "three", db)["status"]["result"]["status"] == "done"
    return second["status"]["run_id"]


@pytest.mark.crash
@pytest.mark.parametrize(
    "crash",
    [
        "continue",  # inside the second turn's version step, before it saved
        "after_llm:/llm:0",  # after the version step saved, the model call unsaved
    ],
)
@pytest.mark.parametrize("tmp_stores", BOTH, indirect=True)
def test_a_kill_in_the_second_turn_serves_the_same_views(tmp_path, tmp_stores, crash):
    (tmp_path / "control").mkdir()
    (tmp_path / "killed").mkdir()
    three_turns(tmp_path / "control")  # uninterrupted, on its own SQLite file
    run_id = three_turns(tmp_path / "killed", crash, url(tmp_stores))
    control, killed = requests(tmp_path / "control"), requests(tmp_path / "killed")
    assert len(control) == 3
    second = [m for m in killed if text(m[-1]) == "two"]
    assert second and all(m == control[1] for m in second)  # each try, one view
    assert killed[-1] == control[2]  # turn three sees both turns, as uninterrupted
    report = drive(tmp_path / "killed", "replay", run_id, url(tmp_stores))["report"]
    assert report["first_divergence"] is None and report["live_calls"] == 0


@pytest.mark.crash
@pytest.mark.parametrize("tmp_stores", BOTH, indirect=True)
def test_a_kill_before_the_last_checkpoint_keeps_the_finished_turn(
    tmp_path, tmp_stores
):
    """Turn one's output is written, then the process dies before LangGraph
    saves the run's last checkpoint: turn two still goes on from turn one."""
    db = url(tmp_stores)
    assert drive(tmp_path, "start", "one", db, crash="final_writes") is None
    second = drive(tmp_path, "start", "two", db)
    assert second["status"]["result"]["answer"] == "re two"
    assert [text(m) for m in requests(tmp_path)[-1][1:]] == [
        "one",
        "",
        "Final answer accepted.",
        "two",
    ]


def _registry(*agents):
    from kernel.agent import build_registry

    return build_registry(list(agents))


@pytest.mark.parametrize("runtime", RUNTIMES)
async def test_fresh_host_start_replaces_only_the_continuation(tmp_path, runtime):
    model = chat_model()
    h = harness(tmp_path, SQLITE, runtime, model)

    first = await h.host.start("t", "chat", "one")
    reset = await h.host.start("t", "chat", "two", fresh=True)
    third = await h.host.start("t", "chat", "three")

    assert len({first.run_id, reset.run_id, third.run_id}) == 3
    assert view(model.requests[1]) == [("user", "two")]
    assert view(model.requests[2]) == [*turn("two"), ("user", "three")]
    assert h._recordings.started(first.run_id).thread_id == "t"
    assert h._recordings.started(reset.run_id).previous is None
    replay = await h.replay(reset.run_id)
    assert replay.first_divergence is None and replay.live_calls == 0


@pytest.mark.parametrize("runtime", RUNTIMES)
async def test_a_failed_fresh_start_does_not_revive_carried_state(tmp_path, runtime):
    model = chat_model()
    h = harness(tmp_path, SQLITE, runtime, model)

    await h.host.start("t", "chat", "one")
    failed = await h.host.start("t", "chat", "fail", fresh=True)
    assert isinstance(failed, Finished) and failed.result.status == "failed"
    await h.host.start("t", "chat", "three")

    assert view(model.requests[1]) == [("user", "fail")]
    assert view(model.requests[-1]) == [("user", "three")]


async def test_http_run_creation_can_start_fresh_on_the_same_thread(api_client):
    model = chat_model()
    files = {"chat": "---\ndescription: Chats\n---\nChat.\n"}
    api = await api_client(files, model, auth="header")
    client = api.client("alice", "acme")
    thread, first, _ = await api.start(client, "chat", "one")
    await api.wait(client, thread, first, "done")
    url = f"/threads/{thread}/runs"

    headers = {"Idempotency-Key": "reset"}
    body = {"agent": "chat", "task": "two", "fresh": True}
    reset = await client.post(url, json=body, headers=headers)
    assert reset.status_code == 200, reset.text
    second = reset.json()["run_id"]
    await api.wait(client, thread, second, "done")
    retry = await client.post(url, json=body, headers=headers)
    assert retry.json()["run_id"] == second
    conflicting = await client.post(url, json=body | {"fresh": False}, headers=headers)
    assert conflicting.status_code == 422

    continued = await client.post(url, json={"agent": "chat", "task": "three"})
    assert continued.status_code == 200, continued.text
    third = continued.json()["run_id"]
    await api.wait(client, thread, third, "done")
    assert [r["run_id"] for r in await api.runs(client, thread)] == [
        first,
        second,
        third,
    ]
    assert [view(request) for request in model.requests] == [
        [("user", "one")],
        [("user", "two")],
        [*turn("two"), ("user", "three")],
    ]
