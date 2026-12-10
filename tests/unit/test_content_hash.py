"""A2's prompt hash and skill versions: fixed values, because both are stored (K9, C3)."""

from agents.prompts import load_prompts
from features.skills import parse_skill_md

PROMPT_HASH = "995aee2235ffa9c8db0e53e46cc9ae599f7b18c3b1ea0375afca9e01575f1ded"
SKILL_VERSION = "0d2745d808bbca483867f1287f9715a2ea8e5a95a235c95627b00cd0282dfe6b"


def write(path, data: bytes):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def test_prompt_hash_is_pinned(tmp_path):
    write(tmp_path / "system.md", "You count wörds.\r\n".encode())
    write(tmp_path / "tools" / "count.md", b"Count the words.")
    assert load_prompts(tmp_path).hash == PROMPT_HASH


def test_skill_version_is_pinned_and_equals_the_prompt_hash_of_its_folder(tmp_path):
    folder = tmp_path / "triage"
    skill = "---\nname: triage\ndescription: Sort reports ✓\n---\nSteps.\n"
    write(folder / "SKILL.md", skill.encode())
    write(folder / "refs" / "guide.md", b"Read the log first.\n")
    assert parse_skill_md(folder / "SKILL.md").version == SKILL_VERSION
    assert load_prompts(folder).hash == SKILL_VERSION
