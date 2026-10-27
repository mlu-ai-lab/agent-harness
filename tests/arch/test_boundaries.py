"""G1–G4 are executable source checks and pass on interface-only stubs (#1)."""

import ast
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PRODUCTION = (
    "kernel",
    "contract",
    "features",
    "ports",
    "runtimes",
    "agents",
    "server",
    "evals",
    "optimize",
    "scripts",
)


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


def langgraph_execution_calls(source):
    """Track statically identifiable LangGraph values, not arbitrary .invoke().

    Covers aliases, graph constructors, .compile(), entrypoints, annotations,
    and local factories. Dynamic factories must annotate the graph they return.
    """
    tree = ast.parse(source)
    modules, constructors, decorators, graph_types = set(), set(), set(), set()
    graph_names = {
        "StateGraph",
        "MessageGraph",
        "Graph",
        "CompiledGraph",
        "CompiledStateGraph",
        "Pregel",
        "PregelProtocol",
    }
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.update(
                alias.asname or alias.name.split(".")[0]
                for alias in node.names
                if alias.name == "langgraph" or alias.name.startswith("langgraph.")
            )
        elif (
            isinstance(node, ast.ImportFrom)
            and node.module
            and node.module.startswith("langgraph.")
        ):
            for alias in node.names:
                name = alias.asname or alias.name
                if alias.name in graph_names:
                    constructors.add(name)
                    graph_types.add(name)
                if alias.name == "entrypoint":
                    decorators.add(name)

    def qualified(expr):
        return ast.unparse(expr) if expr is not None else ""

    graphs, factories = set(), set()
    parents = {
        child: parent
        for parent in ast.walk(tree)
        for child in ast.iter_child_nodes(parent)
    }

    def scope(node):
        enclosing = []
        parent = parents.get(node)
        while parent is not None:
            if isinstance(
                parent, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
            ):
                enclosing.append(parent)
            parent = parents.get(parent)
        return tuple(reversed(enclosing))

    def symbol(node, name=None):
        name = qualified(node) if name is None else name
        enclosing = scope(node)
        if name.startswith(("self.", "cls.")):
            for index in range(len(enclosing) - 1, -1, -1):
                if isinstance(enclosing[index], ast.ClassDef):
                    enclosing = enclosing[: index + 1]
                    break
        return enclosing, name

    bound = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Name, ast.Attribute)) and isinstance(
            node.ctx, ast.Store
        ):
            bound.add(symbol(node))
        elif isinstance(node, ast.arg):
            bound.add(symbol(node, node.arg))
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            bound.add(symbol(node, node.name))

    def resolves(node, symbols):
        enclosing, name = symbol(node)
        for length in range(len(enclosing), -1, -1):
            key = enclosing[:length], name
            if key in symbols:
                return True
            if key in bound:
                return False
        return False

    def imported(expr, names):
        name = qualified(expr)
        return name in names or (
            isinstance(expr, ast.Attribute)
            and name.split(".")[0] in modules
            and expr.attr in graph_names | {"entrypoint"}
        )

    def graph_annotation(expr):
        if isinstance(expr, ast.Constant) and isinstance(expr.value, str):
            expr = ast.parse(expr.value, mode="eval").body
        if isinstance(expr, ast.Subscript):
            expr = expr.value
        return imported(expr, graph_types)

    def graph_value(expr):
        if expr is None:
            return False
        if resolves(expr, graphs):
            return True
        if isinstance(expr, ast.Call):
            if imported(expr.func, constructors) or resolves(expr.func, factories):
                return True
            return (
                isinstance(expr.func, ast.Attribute)
                and expr.func.attr == "compile"
                and graph_value(expr.func.value)
            )
        return False

    # Each iteration only adds names; aliases/factories can refer forward.
    previous = None
    while previous != (frozenset(graphs), frozenset(factories)):
        previous = (frozenset(graphs), frozenset(factories))
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                if any(
                    imported(d.func if isinstance(d, ast.Call) else d, decorators)
                    for d in node.decorator_list
                ):
                    graphs.add(symbol(node, node.name))
                if graph_annotation(node.returns) or any(
                    isinstance(child, ast.Return) and graph_value(child.value)
                    for child in ast.walk(node)
                ):
                    factories.add(symbol(node, node.name))
                for arg in (
                    *node.args.posonlyargs,
                    *node.args.args,
                    *node.args.kwonlyargs,
                ):
                    if graph_annotation(arg.annotation):
                        graphs.add(symbol(arg, arg.arg))
            elif isinstance(node, ast.AnnAssign) and graph_annotation(node.annotation):
                graphs.add(symbol(node.target))
            elif isinstance(node, ast.Assign) and graph_value(node.value):
                graphs.update(symbol(target) for target in node.targets)
    return [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr in {"invoke", "ainvoke", "stream", "astream"}
        and graph_value(node.func.value)
    ]


def test_G4_langgraph_execution_is_local_and_synchronous():
    violations = []
    for path in files():
        for node in langgraph_execution_calls(path.read_text()):
            sync = any(
                k.arg == "durability"
                and isinstance(k.value, ast.Constant)
                and k.value.value == "sync"
                for k in node.keywords
            )
            if path.relative_to(ROOT).as_posix() != "runtimes/langgraph.py" or not sync:
                violations.append((str(path.relative_to(ROOT)), node.lineno))
    assert violations == []
