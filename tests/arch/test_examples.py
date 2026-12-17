"""G6 (building blocks, #157): the reference agents use the harness only as an
agent author does (ADR 0068).

Each `examples/<agent>/` folder of a reference agent holds only markdown agent
files, @tool modules and data. A tool module imports `agents.tools`, the standard
library and the libraries its tools call, never `kernel`, `contract`, `features`,
`ports`, `runtimes` or any other harness module.
"""

import ast
from pathlib import Path

from tests.blocks import EXAMPLES, REFERENCE_AGENTS, reference_agent
from tests.support import stub_xfail

OURS = {
    "kernel",
    "contract",
    "features",
    "ports",
    "runtimes",
    "agents",
    "server",
    "tests",
}
ALLOWED_OURS = {"agents.tools"}


def imported(tree):
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            yield from (alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            yield "." * node.level + (node.module or "")


def is_tool(decorator):
    target = decorator.func if isinstance(decorator, ast.Call) else decorator
    name = (
        target.attr if isinstance(target, ast.Attribute) else getattr(target, "id", "")
    )
    return name == "tool"


def problems(folder: Path) -> list[str]:
    """Every way `folder` breaks G6, as `<file>: <reason>`."""
    found = []
    agents = sorted((folder / "agents").glob("*.md"))
    if not agents:
        found.append("agents/: no markdown agent file")
    for path in sorted(p for p in folder.rglob("*") if p.is_file()):
        rel = str(path.relative_to(folder))
        if "__pycache__" in path.parts:
            continue
        if path.suffix != ".py":
            continue  # markdown agent files and data
        if path.relative_to(folder).parts[0] == "project":
            continue  # the coding agent's toy project is its data (ADR 0077)
        tree = ast.parse(path.read_text())
        if path.name == "__init__.py" and not tree.body:
            continue
        tools = [
            node
            for node in ast.walk(tree)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            and any(is_tool(d) for d in node.decorator_list)
        ]
        if not tools:
            found.append(f"{rel}: a Python file that defines no @tool")
        for name in imported(tree):
            top = name.split(".")[0]
            if name.startswith("."):
                found.append(f"{rel}: relative import {name!r}")
            elif top in OURS and name not in ALLOWED_OURS:
                found.append(f"{rel}: imports {name!r}")
            elif top == "examples":
                found.append(f"{rel}: imports another example, {name!r}")
    return found


@stub_xfail("#157")
def test_G6_reference_agents_are_agent_files_tools_and_data():
    reference_agent("coding")  # NotImplementedError until #157 lands
    present = [n for n in REFERENCE_AGENTS if (EXAMPLES / n / "agents").is_dir()]
    assert {name: problems(EXAMPLES / name) for name in present} == {
        name: [] for name in present
    }


def test_G6_the_check_catches_harness_internals(tmp_path):
    folder = tmp_path / "demo"
    (folder / "agents").mkdir(parents=True)
    (folder / "agents" / "demo.md").write_text("---\ndescription: d\n---\nHi.\n")
    (folder / "data").mkdir()
    (folder / "data" / "items.csv").write_text("id\n1\n")
    good = "import csv\nfrom agents.tools import tool\n\n@tool\ndef f() -> int:\n    return 1\n"
    (folder / "tools.py").write_text(good)
    assert problems(folder) == []
    (folder / "tools.py").write_text(good + "from kernel.effects import ToolSpec\n")
    (folder / "helpers.py").write_text("from agents.harness import Harness\n")
    (folder / "pkg").mkdir()
    (folder / "pkg" / "__init__.py").write_text("")
    assert problems(folder) == [
        "helpers.py: a Python file that defines no @tool",
        "helpers.py: imports 'agents.harness'",
        "tools.py: imports 'kernel.effects'",
    ]
