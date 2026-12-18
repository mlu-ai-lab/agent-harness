"""The glossary as one file per term under docs/glossary/ (ADR 0123)."""

import importlib.util
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts/glossary.py"

INDEX = """# Words

What the words mean.

How to add one.

## Sections

- [Runs and steps](docs/glossary/runs-and-steps/)
- [Process (M2)](docs/glossary/process-m2/)
"""


def load():
    spec = importlib.util.spec_from_file_location("glossary_under_test", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def term(root: Path, section: str, name: str, body: str = "What it is.") -> Path:
    path = root / "docs/glossary" / section / f"{load().slug(name)}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"**{name}**:\n{body}\n")
    return path


@pytest.fixture
def glossary(tmp_path, monkeypatch):
    module = load()
    (tmp_path / "GLOSSARY.md").write_text(INDEX)
    term(tmp_path, "runs-and-steps", "Run id")
    term(tmp_path, "runs-and-steps", "run")
    term(tmp_path, "runs-and-steps", "Idempotency key (start)")
    term(tmp_path, "process-m2", "Spec PR", "One PR.\n_Avoid_: grilling PR")
    monkeypatch.setattr(module, "REPO", tmp_path)
    return module


def test_the_repo_glossary_is_well_formed():
    assert load().problems() == []


def test_show_prints_sections_in_order_and_terms_a_to_z(glossary):
    assert glossary.show() == (
        "# Words\n\nWhat the words mean.\n\n"
        "## Runs and steps\n\n"
        "**Idempotency key (start)**:\nWhat it is.\n\n"
        "**run**:\nWhat it is.\n\n"
        "**Run id**:\nWhat it is.\n\n"
        "## Process (M2)\n\n"
        "**Spec PR**:\nOne PR.\n_Avoid_: grilling PR\n"
    )
    assert glossary.problems() == []


def test_check_finds_each_broken_rule(glossary, tmp_path):
    glossary_dir = tmp_path / "docs/glossary"
    (glossary_dir / "runs-and-steps/run-id.md").rename(
        glossary_dir / "runs-and-steps/runid.md"
    )
    (glossary_dir / "process-m2/spec-pr.md").write_text(
        "**Spec PR**:\nOne PR.\n\nMore.\n"
    )
    (glossary_dir / "runs-and-steps/notes.md").write_text("Just notes.\n")
    term(tmp_path, "process-m2", "Run")
    term(tmp_path, "budgets", "Cap")
    (glossary_dir / "loose.md").write_text("**Loose**:\nx\n")
    assert glossary.problems() == [
        "docs/glossary/budgets/: not listed in GLOSSARY.md",
        "docs/glossary/loose.md: terms go in a section's folder",
        "docs/glossary/process-m2/spec-pr.md: one block, no blank line, ending in one newline",
        "docs/glossary/runs-and-steps/notes.md: should start `**Term**:` on its own line",
        "docs/glossary/runs-and-steps/run.md: 'run' is also docs/glossary/process-m2/run.md",
        "docs/glossary/runs-and-steps/runid.md: should be named run-id.md",
    ]


def test_check_finds_a_section_line_that_does_not_match_its_folder(glossary, tmp_path):
    index = tmp_path / "GLOSSARY.md"
    index.write_text(
        INDEX.replace("(docs/glossary/process-m2/)", "(docs/glossary/process/)")
        + "- [Budgets](docs/glossary/budgets/)\n"
    )
    assert glossary.problems() == [
        "GLOSSARY.md: section 'Process (M2)' should link docs/glossary/process-m2/",
        "GLOSSARY.md: docs/glossary/budgets/ has no terms",
        "GLOSSARY.md: docs/glossary/process/ has no terms",
        "docs/glossary/process-m2/: not listed in GLOSSARY.md",
    ]


def git(root, *args):
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
        cwd=root,
        check=True,
        capture_output=True,
    )


def test_branches_that_add_neighbouring_terms_merge_cleanly(glossary, tmp_path):
    git(tmp_path, "init", "-q", "-b", "main")
    git(tmp_path, "add", ".")
    git(tmp_path, "commit", "-qm", "base")
    for branch, name in (("one", "Run record"), ("two", "Run status")):
        git(tmp_path, "switch", "-q", "-c", branch, "main")
        term(tmp_path, "runs-and-steps", name)
        git(tmp_path, "add", ".")
        git(tmp_path, "commit", "-qm", branch)
    git(tmp_path, "switch", "-q", "one")
    git(tmp_path, "merge", "-q", "two", "-m", "merge")
    assert glossary.problems() == []
    assert "**Run record**" in glossary.show()
    assert "**Run status**" in glossary.show()
