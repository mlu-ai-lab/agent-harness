"""Host.fork on both hosts, beyond U70 (S8, #51, ADR 0122): what a fork reuses,
what it asks again, what it refuses, and what it leaves of its source."""

import pytest

from agents.harness import Harness
from agents.tools import tool
from contract.forks import ForkDiverged
from kernel.context import RunContext
from kernel.ports import Finished, Paused
from runtimes.wiring import Backend
from tests.support import AutoHuman, ScriptedModel, backends, final, response

ALICE = RunContext(user_id="alice", tenant_id="acme")
CALLS: list[tuple[str, str]] = []  # (tool, idempotency key or argument)


@tool
def look(topic: str) -> str:
    """Look a topic up."""
    CALLS.append(("look", topic))
    return f"{topic}: steady"


@tool(risk="write", approval=True)
def publish(text: str) -> str:
    """Publish, once a human approves."""
    CALLS.append(("publish", text))
    return "published " + text


LEAD = "---\ndescription: Publishes\ntools: [look, publish]\n---\nLook, then publish.\n"


def script(answer="done"):
    return {
        ("llm:0",): response(
            calls=[
                ("c0", "look", {"topic": "signups"}),
                ("c1", "publish", {"text": "report"}),
            ]
        ),
        ("llm:1",): response(calls=[("c0", "look", {"topic": "again"})]),
        ("llm:2",): final(answer),
    }


@pytest.fixture(autouse=True)
def fresh():
    CALLS.clear()


def harness(tmp_path, model, runtime, **options):
    agents = tmp_path / "agents"
    agents.mkdir(exist_ok=True)
    (agents / "lead.md").write_text(options.pop("lead", LEAD))
    return Harness.from_dir(
        agents,
        model=model,
        tools=[look, publish],
        runtime=runtime,
        home=tmp_path / "store",
        **options,
    )


# ---- PlainHost: E2's replay from step k ------------------------------------------


async def test_a_plain_fork_settles_reused_questions_as_the_source_did(tmp_path):
    human = AutoHuman()
    source = harness(tmp_path, ScriptedModel(script()), "plain", human=human)
    done = await source.run("lead", "Publish", thread="orig", context=ALICE)
    assert isinstance(done, Finished) and len(human.requests) == 1
    model, again = ScriptedModel(script("v2")), AutoHuman()
    forking = harness(tmp_path, model, "plain", human=again)

    fork = await forking.fork("orig", from_step=1, into="f")
    assert isinstance(fork, Finished) and fork.result.answer == "v2"
    assert again.requests == []  # the approval came from the recording
    assert [r.path for r in model.requests] == [("llm:1",), ("llm:2",)]
    assert CALLS == [  # turn 1's look and publish ran once, in the source
        ("look", "signups"),
        ("publish", "report"),
        ("look", "again"),
        ("look", "again"),
    ]
    assert fork.result.side_effects == []  # the publish was the source's


async def test_a_forks_recording_holds_its_reused_steps_so_it_replays(tmp_path):
    source = harness(tmp_path, ScriptedModel(script()), "plain", human=AutoHuman())
    await source.run("lead", "Publish", thread="orig", context=ALICE)
    forking = harness(tmp_path, ScriptedModel(script()), "plain", human=AutoHuman())
    fork = await forking.fork("orig", from_step=2, into="f")

    report = await forking.replay(fork.run_id)
    assert report.first_divergence is None and report.live_calls == 0
    assert report.result is not None
    # The replay runs the reused publish through a ledger of its own, so only
    # its side effects differ from the fork's.
    replayed = report.result.model_copy(update={"side_effects": []})
    assert replayed == fork.result


async def test_a_fork_takes_its_sources_tenant_and_records_where_it_came_from(
    tmp_path,
):
    source = harness(tmp_path, ScriptedModel(script()), "plain", human=AutoHuman())
    stores = Backend(source.database)
    stores.owners.claim("orig", tenant_id="acme", user_id="alice")
    original = await source.run("lead", "Publish", thread="orig", context=ALICE)
    fork = await source.fork("orig", from_step=1, into="f")

    assert stores.owners.owner("f") == "acme"
    assert stores.forks.source(fork.run_id).model_dump() == {
        "thread_id": "orig",
        "run_id": original.run_id,
        "from_step": 1,
    }
    assert stores.outbox.thread("f", tenant_id="acme")  # every row is acme's


@pytest.mark.parametrize("runtime", ["plain", "langgraph"])
async def test_a_fork_refuses_what_it_cant_reuse_before_writing_anything(
    tmp_path, runtime
):
    options = {"human": AutoHuman()} if runtime == "plain" else {}
    model = ScriptedModel(
        {("llm:0",): response(calls=[("c0", "look", {"topic": "x"})])}
        | {("llm:1",): final("ok")}
    )
    source = harness(tmp_path, model, runtime, **options)
    await source.run("lead", "Look", thread="orig", context=ALICE)
    await source.run("lead", "Look", thread="other", context=ALICE)
    stores = Backend(source.database)

    with pytest.raises(ValueError, match="made 2 turn"):
        await source.fork("orig", from_step=3, into="f1")
    with pytest.raises(ValueError, match="from_step"):
        await source.fork("orig", from_step=0, into="f2")
    with pytest.raises(ValueError, match="no run"):
        await source.fork("nothing", from_step=1, into="f3")
    with pytest.raises(ValueError, match="already has runs"):
        await source.fork("orig", from_step=1, into="other")
    for thread in ("f1", "f2", "f3"):
        assert stores.outbox.thread(thread) == []
        assert stores.timeline.facts(thread) == []
        assert stores.owners.owner(thread) is None


async def test_a_plain_host_without_a_database_has_nothing_to_fork_from():
    from kernel.agent import build_registry
    from runtimes.plain import PlainHost

    host = PlainHost(build_registry([]), model=ScriptedModel({}), tools=None)
    with pytest.raises(ValueError, match="database"):
        await host.fork("t", from_step=1)


# ---- LangGraphHost: time travel into a new thread ----------------------------------


async def test_a_paused_run_forked_from_its_last_step_asks_again_in_the_fork(
    tmp_path,
):
    source = harness(tmp_path, ScriptedModel(script()), "langgraph")
    paused = await source.run("lead", "Publish", thread="orig", context=ALICE)
    assert isinstance(paused, Paused)
    model = ScriptedModel(script("moved"))
    forking = harness(tmp_path, model, "langgraph")

    asked = await forking.fork("orig", from_step=1, into="f")
    assert isinstance(asked, Paused)  # the open question, asked again
    [request] = asked.requests
    assert (request.scope.thread_id, request.scope.run_id) == ("f", asked.run_id)
    assert request.approval_id == paused.requests[0].approval_id  # positional
    assert model.requests == [] and CALLS == [("look", "signups")]

    done = await forking.resume(
        "f", {request.approval_id: forking.approve(request, "Mi")}
    )
    assert isinstance(done, Finished) and done.result.answer == "moved"
    assert CALLS[1] == ("publish", "report")  # live, in the fork's run scope
    assert [e.path for e in done.result.side_effects] == [("tool:0.1",)]

    # The source still waits on its own question, in its own run scope.
    [still] = (await forking.resume("orig", {})).requests
    assert still.scope.thread_id == "orig"


async def test_a_sources_later_answers_never_reach_its_fork(tmp_path):
    source = harness(tmp_path, ScriptedModel(script()), "langgraph")
    paused = await source.run("lead", "Publish", thread="orig", context=ALICE)
    asked = await source.fork("orig", from_step=1, into="f")
    [mine] = asked.requests
    [theirs] = paused.requests
    await source.resume("orig", {theirs.approval_id: source.approve(theirs, "Mi")})

    denied = source.approve(mine, "Mi", approved=False, message="not this one")
    done = await source.resume("f", {mine.approval_id: denied})
    assert isinstance(done, Finished)
    assert CALLS.count(("publish", "report")) == 1  # the source's, not the fork's
    assert done.result.side_effects == []


async def test_a_fork_of_a_fork_reuses_what_each_generation_saved(tmp_path):
    lead = "---\ndescription: Looks\ntools: [look]\n---\nLook three times.\n"
    turns = {
        (f"llm:{n}",): response(calls=[("c0", "look", {"topic": f"t{n}"})])
        for n in range(3)
    }
    first = harness(
        tmp_path,
        ScriptedModel(turns | {("llm:3",): final("v1")}),
        "langgraph",
        lead=lead,
    )
    await first.run("lead", "Look", thread="orig", context=ALICE)
    second = ScriptedModel(turns | {("llm:3",): final("v2")})
    middle = harness(tmp_path, second, "langgraph", lead=lead)
    await middle.fork("orig", from_step=1, into="f1")
    assert [r.path for r in second.requests] == [("llm:1",), ("llm:2",), ("llm:3",)]

    third = ScriptedModel(turns | {("llm:3",): final("v3")})
    last = harness(tmp_path, third, "langgraph", lead=lead)
    done = await last.fork("f1", from_step=3, into="f2")
    assert done.result.answer == "v3"
    assert [r.path for r in third.requests] == [("llm:3",)]
    looked = [topic for _, topic in CALLS]
    assert looked == ["t0", "t1", "t2", "t1", "t2"]  # the second fork looked at none


async def test_a_fork_past_the_sources_saved_turns_stops_before_calling(
    tmp_path, monkeypatch
):
    """A paused run's recording counts one turn, so k=2 is refused up front;
    without it, the fork's root model call for turn 2, which the source never
    saved, raises instead of calling the model."""
    model = ScriptedModel(script())
    source = harness(tmp_path, model, "langgraph")
    await source.run("lead", "Publish", thread="orig", context=ALICE)
    with pytest.raises(ValueError, match="made 1 turn"):
        await source.fork("orig", from_step=2, into="f1")

    recordings = source.host.backend.recordings
    monkeypatch.setattr(recordings, "run", lambda run_id: [])  # never recorded
    asked = await source.fork("orig", from_step=2, into="f2")
    [request] = asked.requests
    with pytest.raises(ForkDiverged, match="llm:1"):
        await source.resume("f2", {request.approval_id: source.approve(request, "Mi")})
    assert [r.path for r in model.requests] == [("llm:0",)]


@pytest.mark.parametrize("tmp_stores", backends(None), indirect=True)
async def test_a_langgraph_fork_works_on_either_backend(tmp_path, tmp_stores):
    database = tmp_stores.database if tmp_stores.backend == "postgres" else None
    source = harness(tmp_path, ScriptedModel(script()), "langgraph", database=database)
    try:
        paused = await source.run("lead", "Publish", thread="orig", context=ALICE)
        [theirs] = paused.requests
        await source.resume("orig", {theirs.approval_id: source.approve(theirs, "Mi")})
        model = ScriptedModel(script("forked"))
        forking = harness(tmp_path, model, "langgraph", database=database)
        try:
            done = await forking.fork("orig", from_step=2, into="f")
        finally:
            forking.close()
    finally:
        source.close()
    assert isinstance(done, Finished) and done.result.answer == "forked"
    assert [r.path for r in model.requests] == [("llm:2",)]
    assert CALLS == [("look", "signups"), ("publish", "report"), ("look", "again")]
