"""Version stamps (K9, ADR 0025, ADR 0038): what a stamp holds, where it is
recorded, and what a resumed run does when the code changed."""

import json
from hashlib import sha256

import pytest

from agents.harness import Harness
from agents.toolloop import ToolLoopBrain
from contract.approvals import ApprovalsExtension
from contract.sqlite import SQLiteApprovalStore
from kernel.agent import make_agent
from kernel.brain import Pins, SkillPin
from kernel.effects import Decision, RunAgent
from kernel.ports import Finished, Paused
from kernel.version import VersionChanged, compare, stamp
from ports.jsonschema import JsonSchemaValidator
from tests.harness import host
from tests.support import ScriptBrain, ScriptedModel, State, call, spec

SEND = spec("send", requires_approval=True)
TOOL = spec("send")  # make_agent needs no approvals for it


def canonical_hash(schema):
    """The requirement: sha256 of the schema's canonical JSON (sorted keys, compact)."""
    text = json.dumps(schema, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return sha256(text.encode()).hexdigest()


def pinned(name, version):
    return SkillPin(name=name, description="", version=version, trusted=True, files={})


# What a stamp holds ---------------------------------------------------------


def test_a_stamp_records_prompt_model_tools_skills_and_state_version():
    brain = ToolLoopBrain(
        "lead", "Be brief.", [TOOL], skills=["funnel"], settings={"model": "m-1"}
    )
    pins = Pins(skills={"funnel": pinned("funnel", "abc")})
    stamped = stamp(make_agent(brain), pins)
    assert stamped.agent == "lead"
    assert stamped.prompt_hash == sha256(b"Be brief.").hexdigest()
    assert stamped.model == "m-1"
    # The brain's tools, read_skill included; final_answer is the brain's own.
    assert stamped.tool_schemas == {
        "send": canonical_hash(TOOL.input_schema),
        "read_skill": canonical_hash(brain.tools[-1].input_schema),
    }
    assert stamped.skills == {"funnel": "abc"}
    assert stamped.state_version == 2


def test_a_tool_hash_covers_only_its_input_schema_in_canonical_form():
    reordered = TOOL.model_copy(
        update={
            "description": "other words",
            "input_schema": dict(reversed(list(TOOL.input_schema.items()))),
        }
    )
    widened = TOOL.model_copy(
        update={"input_schema": {**TOOL.input_schema, "required": ["value"]}}
    )

    def hashed(tool):
        return stamp(make_agent(ScriptBrain(tools=[tool])), Pins()).tool_schemas

    assert hashed(reordered) == hashed(TOOL)
    assert hashed(widened)["send"] != hashed(TOOL)["send"]


def test_a_brain_without_prompt_hash_or_model_stamps_empty_and_none():
    stamped = stamp(make_agent(ScriptBrain(name="plain")), Pins())
    assert (stamped.prompt_hash, stamped.model, stamped.state_version) == ("", None, 1)


def test_compare_names_each_changed_field_with_whole_tool_dicts():
    old = stamp(make_agent(ToolLoopBrain("a", "p", [TOOL])), Pins())
    new = old.model_copy(update={"model": "m-2", "tool_schemas": {"send": "x"}})
    assert compare(old, old) == {}
    assert compare(old, new) == {
        "model": (None, "m-2"),
        "tool_schemas": (old.tool_schemas, {"send": "x"}),
    }


def test_a_tool_loop_brain_exposes_its_prompt_hash_and_model():
    brain = ToolLoopBrain("a", "Be brief.", [], settings={"model": "m-1"})
    assert brain.prompt_hash == sha256(b"Be brief.").hexdigest()
    assert brain.model == "m-1"
    assert ToolLoopBrain("b", "x", []).model is None


def test_an_agent_file_stamps_its_A2_hash(tmp_path):
    from agents.agentfile import load_agent_file

    path = tmp_path / "counter.md"
    path.write_text("---\ndescription: Counts\nmodel: small\n---\nYou count.\n")
    harness = Harness([path], model=ScriptedModel({}), home=tmp_path / "home")
    stamped = stamp(harness.registry.agents["counter"], Pins())
    assert stamped.prompt_hash == load_agent_file(path).prompts.hash
    assert stamped.prompt_hash != sha256(b"You count.").hexdigest()
    assert stamped.model == "small"


# Where it is recorded -------------------------------------------------------


def lead_and_helper(helper_batches=(), lead_batches=None):
    lead = ScriptBrain(
        lead_batches
        or [[RunAgent(effect_id="agent:0.0", agent="helper", task="look")]],
        name="lead",
        tools=[SEND],
        delegates={"ask": "helper"},
    )
    helper = ScriptBrain(helper_batches, name="helper", tools=[SEND])
    return lead, helper


async def test_plain_host_records_every_agents_stamp_without_a_pinner(tmp_path):
    lead, helper = lead_and_helper()
    approvals = ApprovalsExtension(SQLiteApprovalStore(tmp_path / "harness.sqlite"))
    h = host(tmp_path, [lead, helper], extensions=[approvals])
    assert await h.stamps("t") == {}
    await h.start("t", "lead", "task")
    first = await h.stamps("t")
    assert first == {
        (): [stamp(h.registry.agents["lead"], Pins())],
        ("agent:0.0",): [stamp(h.registry.agents["helper"], Pins())],
    }
    lead.model = "m-2"  # a new run on the thread stamps again; only it is listed
    await h.start("t", "lead", "task")
    assert [s.model for s in (await h.stamps("t"))[()]] == ["m-2"]


# What a resumed run does ----------------------------------------------------


def approve(paused):
    return {
        r.approval_id: Decision(approved=True, args_hash=r.args_hash, approver="mi")
        for r in paused.requests
    }


def langgraph(root, brains):
    approvals = ApprovalsExtension(SQLiteApprovalStore(root / "harness.sqlite"))
    return host(
        root,
        brains,
        runtime="langgraph",
        extensions=[approvals],
        validator=JsonSchemaValidator(),
    )


async def test_a_paused_sub_agents_changed_model_needs_accepting(tmp_path):
    lead, helper = lead_and_helper([[call("send", args={"value": "x"})]])
    first = langgraph(tmp_path, [lead, helper])
    paused = await first.start("t", "lead", "task")
    assert isinstance(paused, Paused)
    recorded = await first.stamps("t")

    lead, helper = lead_and_helper([[call("send", args={"value": "x"})]])
    helper.model = "m-2"
    second = langgraph(tmp_path, [lead, helper])
    with pytest.raises(VersionChanged) as changed:
        await second.resume("t", approve(paused))
    assert changed.value.diff == {"model": (None, "m-2")}
    done = await second.resume("t", approve(paused), accept_new_version=True)
    assert isinstance(done, Finished)
    after = await second.stamps("t")
    assert after[()] == recorded[()]
    assert [s.model for s in after[("agent:0.0",)]] == [None, "m-2"]


async def test_a_finished_sub_agents_change_never_stops_the_run(tmp_path):
    batches = [
        [RunAgent(effect_id="agent:0.0", agent="helper", task="look")],
        [call("send", effect_id="tool:1.0", args={"value": "x"})],
    ]
    first = langgraph(tmp_path, list(lead_and_helper(lead_batches=batches)))
    paused = await first.start("t", "lead", "task")
    recorded = await first.stamps("t")

    lead, helper = lead_and_helper(lead_batches=batches)
    helper.model = "m-2"
    second = langgraph(tmp_path, [lead, helper])
    assert isinstance(await second.resume("t", approve(paused)), Finished)
    assert await second.stamps("t") == recorded


class StateV2(State):
    v: int = 2


class BrainV2(ScriptBrain):
    State = StateV2


def gated(cls=ScriptBrain, upgrades=None):
    brain = cls([[call("send", args={"value": "x"})]], name="lead", tools=[SEND])
    brain.upgrades = upgrades or {}
    return brain


async def test_a_state_upgrade_path_resumes_without_accepting(tmp_path):
    paused = await langgraph(tmp_path, [gated()]).start("t", "lead", "task")
    upgraded = []

    def upgrade(state):
        upgraded.append(state["v"])
        return state | {"v": 2}

    second = langgraph(tmp_path, [gated(BrainV2, {1: upgrade})])
    done = await second.resume("t", approve(paused))
    assert isinstance(done, Finished) and done.result.answer == "finished"
    assert upgraded == [1]  # the saved start state was the old version
    assert [s.state_version for s in (await second.stamps("t"))[()]] == [1, 2]


async def test_a_lower_state_version_is_refused_even_when_accepted(tmp_path):
    paused = await langgraph(tmp_path, [gated(BrainV2)]).start("t", "lead", "task")
    second = langgraph(tmp_path, [gated()])
    with pytest.raises(VersionChanged) as changed:
        await second.resume("t", approve(paused), accept_new_version=True)
    assert changed.value.diff == {"state_version": (2, 1)}
    # Refusing changed nothing: the old code still resumes the run.
    third = langgraph(tmp_path, [gated(BrainV2)])
    assert isinstance(await third.resume("t", approve(paused)), Finished)


class StateV3(State):
    v: int = 3


class BrainV3(ScriptBrain):
    State = StateV3


async def test_an_upgraded_run_still_needs_the_path_from_its_saved_state(tmp_path):
    def twice(cls=ScriptBrain, upgrades=None):
        brain = cls(
            [
                [call("send", args={"value": "x"})],
                [call("send", effect_id="tool:1.0", args={"value": "y"})],
            ],
            name="lead",
            tools=[SEND],
        )
        brain.upgrades = upgrades or {}
        return brain

    first = await langgraph(tmp_path, [twice()]).start("t", "lead", "task")
    to_v2 = {1: lambda state: state | {"v": 2}}
    second = await langgraph(tmp_path, [twice(BrainV2, to_v2)]).resume(
        "t", approve(first)
    )
    assert isinstance(second, Paused)
    # The saved start state is still v1: dropping its step strands the state.
    dropped = langgraph(tmp_path, [twice(BrainV3, {2: lambda s: s | {"v": 3}})])
    with pytest.raises(VersionChanged) as changed:
        await dropped.resume("t", approve(second), accept_new_version=True)
    assert changed.value.diff == {"state_version": (2, 3)}
    full = {**to_v2, 2: lambda state: state | {"v": 3}}
    done = await langgraph(tmp_path, [twice(BrainV3, full)]).resume(
        "t", approve(second)
    )
    assert isinstance(done, Finished)
