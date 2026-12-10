"""Version stamps (K9, ADR 0025, ADR 0038): what a stamp holds, where it is
recorded, and what a resumed run does when the code changed."""

import json
from hashlib import sha256

from agents.harness import Harness
from agents.toolloop import ToolLoopBrain
from kernel.agent import make_agent
from kernel.brain import Pins, SkillPin
from kernel.version import compare, stamp
from tests.support import ScriptBrain, ScriptedModel, spec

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
