"""Ticket #33: Harness builds agents from markdown files and brains, keeping M0's rules."""

import pytest

from agents.agentfile import load_agent_file
from agents.harness import Harness
from agents.messages import Msg
from agents.toolloop import ToolLoopBrain, ToolLoopState, delegate_spec
from agents.tools import tool
from contract.approvals import ApprovalsExtension
from contract.ledger import LedgerExtension
from contract.permissions import PermissionsExtension
from contract.sqlite import SQLiteApprovalStore, SQLiteLedgerStore
from features.skills import SkillSource
from kernel.agent import DelegationError, FailClosed, make_agent
from kernel.effects import ToolSpec
from kernel.ports import Finished, Paused, ToolContext
from ports.recording_observer import RecordingObserver
from tests.support import ScriptedModel, response, text, write_skill

SENT: list[str] = []


@tool(risk="write", approval=True)
def send(to: str, ctx: ToolContext) -> str:
    """Send a message."""
    SENT.append(f"{to} {ctx.idempotency_key[:8]}")
    return f"sent to {to}"


@tool
def lookup(key: str) -> str:
    """Look a key up."""
    return key.upper()


class Shouting(ToolLoopBrain):
    """Overrides one loop decision (ADR 0017): a text reply ends the run upper-cased."""

    def on_text_reply(self, state: ToolLoopState, reply: Msg) -> ToolLoopState:
        return state.model_copy(update={"answer": text(reply).upper()})


QUIET = Shouting("quiet", "Speak.", [lookup], description="A prebuilt brain")


def agent_file(folder, name, body="You help.", **meta):
    lines = [f"{k}: {v}" for k, v in {"description": f"The {name}", **meta}.items()]
    path = folder / f"{name}.md"
    path.write_text("---\n" + "\n".join(lines) + f"\n---\n{body}\n")
    return path


def harness(tmp_path, agents, **options):
    options.setdefault("model", ScriptedModel({}))
    return Harness(agents, home=tmp_path / "home", **options)


def added(explained, name):
    return {e["type"]: e["added_by"] for e in explained["agents"][name]["extensions"]}


# Extensions the layer adds ---------------------------------------------------


def test_the_layer_adds_what_each_tool_needs_and_always_permissions(tmp_path):
    mailer = agent_file(tmp_path, "mailer", tools="[send, lookup]")
    reader = ToolLoopBrain("reader", "Read.", [lookup])
    h = harness(tmp_path, [mailer, reader], tools=[send, lookup])
    assert added(h.explain(), "mailer") == {
        "LedgerExtension": "harness",
        "ApprovalsExtension": "harness",
        "PermissionsExtension": "harness",
    }
    assert added(h.explain(), "reader") == {"PermissionsExtension": "harness"}
    [permissions] = [
        e
        for e in h.registry.agents["mailer"].extensions
        if isinstance(e, PermissionsExtension)
    ]
    assert permissions.allowed == {"send", "lookup"}


def test_extensions_you_pass_are_kept_and_not_doubled(tmp_path):
    mailer = agent_file(tmp_path, "mailer", tools="[send]")
    ledger = LedgerExtension(SQLiteLedgerStore(tmp_path / "own.sqlite"))
    limits = PermissionsExtension([send], limits={"send": 1})
    h = harness(
        tmp_path, [mailer], tools=[send], extensions={"mailer": [ledger, limits]}
    )
    assert added(h.explain(), "mailer") == {
        "ApprovalsExtension": "harness",
        "LedgerExtension": "you",
        "PermissionsExtension": "you",
    }
    extensions = h.registry.agents["mailer"].extensions
    assert ledger in extensions and limits in extensions


def test_extensions_for_unknown_or_explicit_agents_raise(tmp_path):
    reader = make_agent(ToolLoopBrain("reader", "Read.", [lookup]))
    with pytest.raises(ValueError, match="nobody"):
        harness(tmp_path, [reader], tools=[lookup], extensions={"nobody": []})
    with pytest.raises(ValueError, match="make_agent"):
        harness(tmp_path, [reader], tools=[lookup], extensions={"reader": []})


def test_skills_add_the_extension_and_need_sources(tmp_path):
    triager = agent_file(tmp_path, "triager", skills="[triage]")
    with pytest.raises(ValueError, match="skills"):
        harness(tmp_path, [triager])
    write_skill(tmp_path, name="triage")
    source = SkillSource(path=tmp_path / "skills" / "trusted", trusted=True)
    h = harness(tmp_path, [triager], skills=[source])  # the host gets a Pinner
    assert added(h.explain(), "triager") == {
        "SkillsExtension": "harness",
        "PermissionsExtension": "harness",
    }


# Explicit Agents keep every kernel check ---------------------------------------


def test_explicit_agents_are_taken_as_they_are(tmp_path):
    with pytest.raises(FailClosed):  # the kernel still fails closed
        make_agent(ToolLoopBrain("mailer", "", [send]))
    explicit = make_agent(ToolLoopBrain("reader", "", [lookup]), max_steps=3)
    h = harness(tmp_path, [explicit], tools=[lookup])
    assert h.registry.agents["reader"] is explicit
    assert h.explain()["agents"]["reader"]["extensions"] == []


def test_an_explicit_delegate_without_side_effect_listing_still_raises(tmp_path):
    class Ledgerish:  # provides "ledger" but can't list side effects (K4)
        stage, provides = 4, frozenset({"ledger"})

    approvals = ApprovalsExtension(SQLiteApprovalStore(tmp_path / "a.sqlite"))
    mailer = ToolLoopBrain("mailer", "", [send], description="Mails")
    child = make_agent(mailer, extensions=[Ledgerish(), approvals])
    lead = agent_file(tmp_path, "lead", delegates="[mailer]")
    with pytest.raises(DelegationError):
        harness(tmp_path, [lead, child], tools=[send])


def test_registry_errors_still_raise(tmp_path):
    lead = agent_file(tmp_path, "lead", delegates="[ghost]")
    with pytest.raises(DelegationError):  # unregistered delegate
        harness(tmp_path, [lead])
    twin = ToolLoopBrain("lead", "", [], description="Python twin")
    with pytest.raises(DelegationError):  # one name, two agents
        harness(tmp_path, [agent_file(tmp_path, "lead"), twin])


def test_tools_need_functions_that_match_their_specs(tmp_path):
    with pytest.raises(ValueError, match="count"):  # not passed to the Harness
        harness(tmp_path, [agent_file(tmp_path, "a", tools="[count]")])
    plain = ToolSpec(**lookup.model_dump() | {"description": "Look up, reworded"})
    h = harness(tmp_path, [ToolLoopBrain("ok", "", [plain])], tools=[lookup])
    assert h.tool_port.tools["lookup"] is lookup
    risky = ToolSpec(**lookup.model_dump() | {"risk": "write"})
    with pytest.raises(FailClosed, match="lookup"):
        harness(tmp_path, [ToolLoopBrain("w", "", [risky])], tools=[lookup])
    with pytest.raises(FailClosed, match="lookup"):
        harness(tmp_path, [ToolLoopBrain("none", "", [plain])])


def test_a_delegate_tool_cannot_shadow_a_tool(tmp_path):
    agent_file(tmp_path, "x")

    @tool(name="ask_x")
    def ask(task: str) -> str:
        """Shadows the delegate tool."""
        return task

    lead = agent_file(tmp_path, "lead", tools="[ask_x]", delegates="[x]")
    with pytest.raises(ValueError, match="ask_x"):
        harness(tmp_path, [lead, tmp_path / "x.md"], tools=[ask])


# Markdown agents name their brain -------------------------------------------


async def test_python_parent_with_a_markdown_child_that_names_its_brain(tmp_path):
    child = agent_file(tmp_path, "child", brain=f"{__name__}:Shouting", model="small")
    parent = ToolLoopBrain(
        "parent",
        "Delegate.",
        [delegate_spec("go", "Run the child")],
        delegates={"go": "child"},
    )
    model = ScriptedModel(
        {
            ("llm:0",): response(calls=[("c", "go", {"task": "hi"})]),
            ("agent:0.0", "llm:0"): response("quiet"),
            ("llm:1",): response("child said it"),
        }
    )
    h = harness(tmp_path, [parent, child], model=model)
    status = await h.run("parent", "start")
    assert isinstance(status, Finished) and status.result.answer == "child said it"
    assert isinstance(h.registry.agents["child"].brain, Shouting)
    child_request = model.requests[1]
    assert child_request.settings == {"model": "small"}  # model: from the file
    assert text(model.requests[-1].messages[-1]) == "QUIET"  # the override ran


async def test_a_markdown_file_can_name_a_prebuilt_brain_instance(tmp_path):
    quiet = agent_file(tmp_path, "quiet", brain=f"{__name__}:QUIET")
    model = ScriptedModel({("llm:0",): response("hush")})
    h = harness(tmp_path, [quiet], model=model, tools=[lookup])
    assert h.registry.agents["quiet"].brain is QUIET
    status = await h.run("quiet", "go")
    assert isinstance(status, Finished) and status.result.answer == "HUSH"
    renamed = agent_file(tmp_path, "loud", brain=f"{__name__}:QUIET")
    with pytest.raises(ValueError, match="quiet"):
        harness(tmp_path, [renamed], tools=[lookup])
    listed = agent_file(tmp_path, "quiet", brain=f"{__name__}:QUIET", tools="[lookup]")
    with pytest.raises(ValueError, match="tools"):  # the instance carries its own
        harness(tmp_path, [listed], tools=[lookup])


# Runs, pauses and resumes ----------------------------------------------------


async def test_langgraph_pauses_for_approval_and_a_second_harness_resumes(tmp_path):
    SENT.clear()
    mailer = agent_file(tmp_path, "mailer", tools="[send]")
    script = {
        ("llm:0",): response(calls=[("s", "send", {"to": "mi"})]),
        ("llm:1",): response("done"),
    }

    def build():
        return harness(
            tmp_path,
            [mailer],
            model=ScriptedModel(script),
            tools=[send],
            runtime="langgraph",
        )

    paused = await build().run("mailer", "mail mi")
    assert isinstance(paused, Paused) and SENT == []
    answers = {r.approval_id: Harness.approve(r, "mi") for r in paused.requests}
    finished = await build().resume(paused, answers)  # a fresh process would do this
    assert isinstance(finished, Finished) and finished.result.answer == "done"
    assert len(SENT) == 1 and SENT[0].startswith("mi ")  # once, after the approval


async def test_each_run_gets_its_own_thread_unless_named(tmp_path):
    observer = RecordingObserver()
    model = ScriptedModel({("llm:0",): response("hi")})
    h = harness(
        tmp_path, [agent_file(tmp_path, "a")], model=model, observers=[observer]
    )
    await h.run("a", "one")
    await h.run("a", "two")
    await h.run("a", "three", thread="mine")
    threads = [
        r["run"]["thread_id"] for r in observer.records if r["kind"] == "run_started"
    ]
    assert len(set(threads)) == 3 and threads[2] == "mine"


def test_from_dir_takes_a_str_and_code_replaces_a_file_of_the_same_name(tmp_path):
    agent_file(tmp_path, "lead", delegates="[helper]")
    agent_file(tmp_path, "helper")
    h = Harness.from_dir(str(tmp_path), model=ScriptedModel({}), home=tmp_path / "home")
    assert h.explain()["agents"]["helper"]["source"] == str(tmp_path / "helper.md")
    helper = ToolLoopBrain("helper", "", [], description="Python helper")
    h = Harness.from_dir(
        tmp_path, agents=[helper], model=ScriptedModel({}), home=tmp_path / "home"
    )
    assert h.registry.agents["helper"].brain is helper


# explain() shows everything the layer generated --------------------------------


def test_explain_shows_what_each_agent_runs_with(tmp_path):
    lead = agent_file(
        tmp_path, "lead", "You lead.", delegates="[counter]", model="small"
    )
    counter = agent_file(
        tmp_path, "counter", description="Counts words", tools="[lookup]"
    )
    h = harness(tmp_path, [lead, counter], tools=[lookup])
    explained = h.explain()
    entry = explained["agents"]["lead"]
    assert entry["source"] == str(lead)
    assert entry["brain"] == "agents.toolloop.ToolLoopBrain"
    assert entry["prompt"] == "You lead."
    assert entry["prompt_hash"] == load_agent_file(lead).prompts.hash
    assert entry["model"] == "small"
    [ask] = entry["tools"]
    assert (ask["name"], ask["description"]) == ("ask_counter", "Counts words")
    assert entry["delegates"] == {"ask_counter": "counter"}
    assert [t["name"] for t in entry["model_tools"]] == ["ask_counter", "final_answer"]
    assert explained["tool_port"] == {"lookup": f"{__name__}.lookup"}
    assert explained["runtime"] == "plain"
