"""Ticket #33: markdown agent files, parsed like SKILL.md and hashed like A2 prompts."""

import pytest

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
