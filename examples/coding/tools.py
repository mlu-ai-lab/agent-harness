"""The coding reference agent's tools (B1, #157): read, edit and test a Python project.

Every tool works on `project/` in the folder the agent runs from, as `just run`
reads `./agents` there (ADR 0067). Run the agent from a copy of `examples/coding/`
so a run never edits the bundled toy project. A path that leaves `project/` is
refused. The tests run on the standard library's unittest, in a child process on
this machine: until the sandbox, that runs the project's code (and the agent's
edits to it) unconfined, so point the agent only at a project you would run.

These are the agent's tools on today's harness. The workspace (#161) and the
sandbox (#160) replace them through the agent file's `workspace:` and `sandbox:`
keys; the names follow Harness `FileSystem`'s so the switch keeps the prompt.
"""

import subprocess
import sys
from pathlib import Path

from agents.tools import tool

PROJECT = Path("project")
SKIPPED = {"__pycache__", ".pytest_cache"}
OUTPUT_CHARS = 8000  # a test run's output beyond this keeps only its tail
TEST_TIMEOUT_S = 120


def _inside(path: str) -> Path | None:
    """`path` under the project, or None when it leaves the project."""
    root = PROJECT.resolve()
    target = (root / path).resolve()
    return target if target.is_relative_to(root) else None


@tool
def list_directory(path: str = ".") -> str:
    """List the files under a folder of the project, one relative path per line."""
    folder = _inside(path)
    if folder is None or not folder.is_dir():
        return f"error: {path!r} is not a folder in the project"
    root = PROJECT.resolve()
    found = [
        str(p.relative_to(root))
        for p in sorted(folder.rglob("*"))
        if p.is_file() and not SKIPPED & set(p.relative_to(root).parts)
    ]
    return "\n".join(found) or "(empty)"


@tool
def read_file(path: str) -> str:
    """Read a text file in the project, given its path relative to the project."""
    target = _inside(path)
    if target is None or not target.is_file():
        return f"error: {path!r} is not a file in the project"
    return target.read_text()


@tool(risk="write", idempotent=True)
def write_file(path: str, content: str) -> str:
    """Write a whole text file in the project, replacing it if it exists."""
    target = _inside(path)
    if target is None or target.is_dir():
        return f"error: {path!r} is not a file path in the project"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content)
    return f"wrote {path} ({len(content)} characters)"


@tool(risk="write")
def edit_file(path: str, old_text: str, new_text: str) -> str:
    """Replace `old_text` with `new_text` in a project file. `old_text` must appear
    exactly once in the file; nothing changes otherwise."""
    target = _inside(path)
    if target is None or not target.is_file():
        return f"error: {path!r} is not a file in the project"
    text = target.read_text()
    count = text.count(old_text) if old_text else 0
    if count != 1:
        return f"error: old_text appears {count} times in {path}; nothing changed"
    target.write_text(text.replace(old_text, new_text, 1))
    return f"edited {path}"


@tool
def run_tests() -> str:
    """Run the project's tests (unittest) and return the exit code and the output."""
    if not PROJECT.is_dir():
        return "error: no project folder here"
    try:
        done = subprocess.run(
            [sys.executable, "-m", "unittest", "-v"],
            cwd=PROJECT,
            capture_output=True,
            text=True,
            timeout=TEST_TIMEOUT_S,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return f"error: the tests ran longer than {TEST_TIMEOUT_S} seconds"
    output = done.stdout + done.stderr
    return f"exit code {done.returncode}\n{output[-OUTPUT_CHARS:]}"
