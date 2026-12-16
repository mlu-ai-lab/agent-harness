"""`just formal sync` writes coverage hashes that two branches can merge (M1 retro item 4)."""

import importlib.util
import subprocess
from pathlib import Path

import pytest

SCRIPT = (
    Path(__file__).resolve().parents[2]
    / ".claude/skills/formal-verify/scripts/formal.py"
)

CHECKS = """# header

[coverage]
"a.py" = "old"
"b.py" = "old"
"c.py" = "old"

# Temporal properties
[temporal]
Ledger = ["DoneIsFinal"]
"""


@pytest.fixture
def formal(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location("formal_under_test", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    (tmp_path / "models").mkdir()
    (tmp_path / "models/checks.toml").write_text(CHECKS)
    for name in ("a.py", "b.py", "c.py"):
        (tmp_path / name).write_text(f"{name} v1\n")
    monkeypatch.setattr(module, "REPO", tmp_path)
    monkeypatch.setattr(module, "MODELS", tmp_path / "models")
    return module


def git(root, *args):
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
        cwd=root,
        check=True,
        capture_output=True,
    )


def test_sync_keeps_everything_outside_coverage_and_is_stable(formal, tmp_path):
    formal.sync()
    once = (tmp_path / "models/checks.toml").read_text()
    formal.sync()
    assert (tmp_path / "models/checks.toml").read_text() == once
    assert once.startswith("# header\n\n[coverage]\n")
    assert once.endswith(
        '\n\n# Temporal properties\n[temporal]\nLedger = ["DoneIsFinal"]\n'
    )
    assert formal.stale() == []


def test_two_branches_syncing_different_files_merge_cleanly(formal, tmp_path):
    formal.sync()
    git(tmp_path, "init", "-q", "-b", "main")
    git(tmp_path, "add", ".")
    git(tmp_path, "commit", "-qm", "base")
    for branch, name in (("one", "a.py"), ("two", "b.py")):
        git(tmp_path, "switch", "-q", "-c", branch, "main")
        (tmp_path / name).write_text(f"{name} v2\n")
        formal.sync()
        git(tmp_path, "commit", "-qam", branch)
    git(tmp_path, "switch", "-q", "one")
    git(tmp_path, "merge", "-q", "two", "-m", "merge")
    assert formal.stale() == []
