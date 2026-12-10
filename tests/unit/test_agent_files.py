"""Ticket #33: markdown agent files, parsed like SKILL.md and hashed like A2 prompts."""

from pathlib import Path

import pytest

from agents.agentfile import load_agent_file, resolve
from agents.prompts import load_prompts, prompts_of
from features.skills import SkillError, parse_skill_md, split_frontmatter


def test_split_frontmatter_names_the_document_and_raises_value_error():
    assert split_frontmatter("---\nname: a\n---\nBody\n") == ({"name": "a"}, "Body\n")
    with pytest.raises(ValueError, match=r"agents/lead\.md must start") as raised:
        split_frontmatter("no frontmatter", document="agents/lead.md")
    assert not isinstance(raised.value, SkillError)
    with pytest.raises(ValueError, match="mapping"):
        split_frontmatter("---\n- a\n---\n")


def test_skill_md_frontmatter_errors_stay_skill_errors(tmp_path):
    (tmp_path / "s").mkdir()
    (tmp_path / "s" / "SKILL.md").write_text("no frontmatter")
    with pytest.raises(SkillError, match=r"SKILL\.md must start"):
        parse_skill_md(tmp_path / "s" / "SKILL.md")


def test_prompts_of_hashes_like_a_prompt_folder(tmp_path):
    (tmp_path / "lead.md").write_bytes(b"---\ndescription: d\n---\nHi\n")
    folder = load_prompts(tmp_path)
    single = prompts_of({"lead.md": b"---\ndescription: d\n---\nHi\n"})
    assert single == folder
    assert prompts_of({"lead.md": b"changed"}).hash != folder.hash


def test_an_agent_file_hashes_like_a_prompt_folder_holding_only_it(tmp_path):
    """A2: one markdown agent file `<agent>.md`, frontmatter included, hashed the
    same way as a prompts folder, with its file name as the path."""
    raw = b"---\ndescription: d\ntools: [count_words]\n---\nHi\n"
    (tmp_path / "agents").mkdir()
    (tmp_path / "agents" / "lead.md").write_bytes(raw)
    (tmp_path / "lead" / "prompts").mkdir(parents=True)
    (tmp_path / "lead" / "prompts" / "lead.md").write_bytes(raw)
    agent = load_agent_file(tmp_path / "agents" / "lead.md")
    assert agent.prompts == load_prompts(tmp_path / "lead" / "prompts")
    (tmp_path / "agents" / "lead.md").write_bytes(raw.replace(b"[count_words]", b"[]"))
    assert load_agent_file(tmp_path / "agents" / "lead.md").prompts.hash != (
        agent.prompts.hash
    )


LEAD = """---
description: Answers questions
model: small
tools: [count_words]
delegates: [counter]
skills: [triage]
max_steps: 7
brain: agents.toolloop:ToolLoopBrain
---
You answer questions.
"""


def test_an_agent_file_is_frontmatter_and_a_prompt(tmp_path):
    (tmp_path / "lead.md").write_text(LEAD)
    agent = load_agent_file(tmp_path / "lead.md")
    assert (agent.name, agent.description, agent.model) == (
        "lead",
        "Answers questions",
        "small",
    )
    assert (agent.tools, agent.delegates, agent.skills) == (
        ["count_words"],
        ["counter"],
        ["triage"],
    )
    assert (agent.max_steps, agent.brain) == (7, "agents.toolloop:ToolLoopBrain")
    assert agent.prompt == "You answer questions."
    assert agent.prompts.hash == load_prompts(tmp_path).hash  # A2's algorithm


def test_defaults_for_a_minimal_file(tmp_path):
    (tmp_path / "counter.md").write_text("---\ndescription: Counts\n---\nCount.\n")
    agent = load_agent_file(tmp_path / "counter.md")
    assert agent.name == "counter" and agent.max_steps == 50
    assert (agent.model, agent.brain, agent.tools) == (None, None, [])


@pytest.mark.parametrize(
    "frontmatter",
    [
        "description: d\ntool: [x]",  # unknown key (a typo)
        "description: d\nprompt: sneaky",  # derived from the body, not settable
        "name: other\ndescription: d",  # must match the file name
        "model: small",  # description is required
        "description: d\nmax_steps: 0",
    ],
)
def test_bad_frontmatter_raises(tmp_path, frontmatter):
    (tmp_path / "lead.md").write_text(f"---\n{frontmatter}\n---\nHi\n")
    with pytest.raises(ValueError):
        load_agent_file(tmp_path / "lead.md")


def test_symlinked_agent_files_raise(tmp_path):
    (tmp_path / "real.md").write_text("---\ndescription: d\n---\n")
    (tmp_path / "lead.md").symlink_to(tmp_path / "real.md")
    with pytest.raises(ValueError, match="symlink"):
        load_agent_file(tmp_path / "lead.md")


def test_resolve_names_an_object_by_module_and_attribute():
    assert resolve("pathlib:Path") is Path
    with pytest.raises(ValueError):
        resolve("pathlib.Path")
