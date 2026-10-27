"""G1–G4 are executable source checks and pass on interface-only stubs (#1)."""

import ast
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PRODUCTION = ("kernel", "contract", "features", "ports", "runtimes", "agents", "server")
FRAMEWORKS = {
    "langgraph",
    "langchain",
    "langchain_core",
    "pydantic_ai",
    "pydantic_ai_harness",
    "google.adk",
    "agent_framework",
    "autogen",
    "crewai",
}


def files():
    return sorted(p for folder in PRODUCTION for p in (ROOT / folder).rglob("*.py"))


def imports(path):
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.Import):
            yield from (alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            yield node.module


def test_G1_kernel_and_contract_have_no_framework_imports():
    violations = [
        (str(p.relative_to(ROOT)), name)
        for p in files()
        if p.relative_to(ROOT).parts[0] in {"kernel", "contract"}
        for name in imports(p)
        if name.split(".")[0]
        not in sys.stdlib_module_names | {"pydantic", "kernel", "contract"}
    ]
    assert violations == []


def test_G2_third_party_libraries_have_one_adapter_module():
    modules = defaultdict(set)
    local = set(PRODUCTION)
    for path in files():
        if path.relative_to(ROOT).parts[0] == "server":
            continue
        for name in imports(path):
            top = name.split(".")[0]
            if top not in sys.stdlib_module_names | local | {"pydantic", "__future__"}:
                modules[top].add(str(path.relative_to(ROOT)))
    assert {lib: paths for lib, paths in modules.items() if len(paths) > 1} == {}


def test_G3_nothing_imports_reference():
    paths = files() + sorted((ROOT / "tests").rglob("*.py"))
    assert [
        (str(p.relative_to(ROOT)), name)
        for p in paths
        for name in imports(p)
        if name == "reference" or name.startswith("reference.")
    ] == []


def test_G4_langgraph_execution_is_local_and_synchronous():
    violations = []
    for path in files():
        for node in ast.walk(ast.parse(path.read_text())):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr in {"invoke", "ainvoke", "stream", "astream"}
            ):
                sync = any(
                    k.arg == "durability"
                    and isinstance(k.value, ast.Constant)
                    and k.value.value == "sync"
                    for k in node.keywords
                )
                if (
                    path.relative_to(ROOT).as_posix() != "runtimes/langgraph.py"
                    or not sync
                ):
                    violations.append((str(path.relative_to(ROOT)), node.lineno))
    assert violations == []
