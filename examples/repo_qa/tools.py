"""Read-only evidence tools for questions about Agent Harness."""

import json
import os
import re
import subprocess
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, TypedDict

from agents.tools import tool
from kernel.effects import ToolFailure

REPO = Path(__file__).resolve().parents[2]
DOCS = {
    "all": ("GLOSSARY.md", "docs/adr", "docs/learn", "prd.md"),
    "guide": ("docs/learn",),
    "adrs": ("docs/adr",),
}
SOURCE_ROOTS = (
    "agents",
    "contract",
    "examples",
    "features",
    "kernel",
    "ports",
    "runtimes",
    "scripts",
    "server",
    "tests",
)
SHA = re.compile(r"[0-9a-f]{40}")
SAFE_PATH = re.compile(r"[\w.-]+(?:/[\w.-]+)*", re.ASCII)
MAX_HITS = 20
MAX_LINES = 80
DEFAULT_READ_LINES = 25
MAX_READ_CHARS = 12000
MAX_BLOB_BYTES = 512 * 1024
MAX_GRAPH_BYTES = 32 * 1024 * 1024


def _git(*args: str, accepted: tuple[int, ...] = (0,)) -> bytes:
    try:
        run = subprocess.run(
            ["git", "--no-replace-objects", "--literal-pathspecs", *args],
            cwd=REPO,
            env={**os.environ, "GIT_ALLOW_PROTOCOL": ""},
            capture_output=True,
            timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise ToolFailure("permanent", "Repository Git data is unavailable") from error
    if run.returncode not in accepted:
        raise ToolFailure(
            "invalid_args", "The requested Git commit or file is unavailable"
        )
    return run.stdout


def _commit(value: str) -> str:
    if value != "HEAD" and not SHA.fullmatch(value):
        raise ToolFailure("invalid_args", "Use HEAD or a full commit SHA")
    sha = _git("rev-parse", "--verify", f"{value}^{{commit}}").decode().strip()
    if value != "HEAD" and sha != value:
        raise ToolFailure("invalid_args", "Use the commit SHA, not a tag object")
    return sha


def _source_path(path: str) -> bool:
    parts = path.split("/")
    if not SAFE_PATH.fullmatch(path) or any(part.startswith(".") for part in parts):
        return False
    return (
        path in ("GLOSSARY.md", "prd.md")
        or (path.endswith(".md") and path.startswith(("docs/learn/", "docs/adr/")))
        or (path.endswith(".py") and len(parts) > 1 and parts[0] in SOURCE_ROOTS)
    )


def _search(query: str, commit: str, paths: tuple[str, ...]) -> dict:
    if not query.strip() or len(query) > 120 or any(c in query for c in "\0\r\n"):
        raise ToolFailure(
            "invalid_args", "Search for one literal phrase of 1–120 characters"
        )
    sha = _commit(commit)
    output = _git(
        "grep",
        "-z",
        "-n",
        "-i",
        "-I",
        "-F",
        "--no-column",
        "--no-color",
        "--max-count=4",
        "-e",
        query,
        sha,
        "--",
        *paths,
        accepted=(0, 1),
    )
    matches = []
    for row in output.decode("utf-8", errors="replace").split("\n"):
        if not row:
            continue
        file, number, snippet = row.split("\0", 2)
        path = file.removeprefix(f"{sha}:")
        if _source_path(path):
            matches.append({"path": path, "line": int(number), "text": snippet[:240]})
            if len(matches) == MAX_HITS:
                break
    return {"commit": sha, "matches": matches}


@tool
def search_docs(
    query: str, commit: str = "HEAD", scope: Literal["all", "guide", "adrs"] = "all"
) -> dict:
    """Find up to 20 literal, case-insensitive documentation matches at HEAD
    or a full commit SHA. Use guide for the learning guide, adrs for decisions,
    or all for both plus the PRD and glossary. Read hits before citing them.
    """
    return _search(query, commit, DOCS[scope])


@tool
def search_code(query: str, commit: str = "HEAD") -> dict:
    """Find up to 20 literal, case-insensitive matches in committed harness
    Python source. Use a distinctive identifier or definition to locate code
    without a graph. Read hits before citing them.
    """
    return _search(query, commit, SOURCE_ROOTS)


@tool
def read_source(
    path: str, start: int, end: int | None = None, commit: str = "HEAD"
) -> dict:
    """Read an inclusive range of up to 80 lines from a committed documentation
    file or harness Python source. Pass a hit's full commit SHA to pin the read.
    Omit end or pass null to read up to 25 lines from start, stopping at EOF.
    Use the returned start and end when citing. Each line is numbered by its
    offset from start.
    """
    if not _source_path(path):
        raise ToolFailure(
            "invalid_args", "Use an allowed repository-relative source path"
        )
    if start < 1 or (end is not None and not start <= end < start + MAX_LINES):
        raise ToolFailure(
            "invalid_args", "Request 1–80 lines with positive line numbers"
        )
    sha = _commit(commit)
    entry = _git("ls-tree", "-z", sha, "--", path)
    if not entry.startswith((b"100644 blob ", b"100755 blob ")):
        raise ToolFailure("invalid_args", "Path is not a regular file at that commit")
    blob = entry.partition(b"\t")[0].split(b" ")[2].decode()
    if int(_git("cat-file", "-s", blob)) > MAX_BLOB_BYTES:
        raise ToolFailure("invalid_args", "Source file exceeds the read limit")
    try:
        lines = _git("cat-file", "blob", blob).decode("utf-8").split("\n")
    except UnicodeDecodeError as error:
        raise ToolFailure("invalid_args", "Source file is not UTF-8 text") from error
    if lines[-1] == "":
        lines.pop()
    if start > len(lines) or (end is not None and end > len(lines)):
        raise ToolFailure("invalid_args", f"The file has {len(lines)} lines")
    if end is None:
        end = min(start + DEFAULT_READ_LINES - 1, len(lines))
    excerpt = [line.removesuffix("\r") for line in lines[start - 1 : end]]
    if sum(map(len, excerpt)) > MAX_READ_CHARS:
        raise ToolFailure(
            "invalid_args", "Read a smaller range to fit the source read limit"
        )
    return {"commit": sha, "path": path, "start": start, "end": end, "lines": excerpt}


class Node(TypedDict):
    id: str
    label: str
    path: str
    location: str | None


class Edge(TypedDict):
    source: str
    target: str
    relation: str
    path: str | None
    location: str | None
    confidence: str | None


@dataclass
class Graph:
    commit: str
    nodes: dict[str, Node]
    edges: list[Edge]

    def require(self, node_id: str) -> Node:
        if node_id not in self.nodes:
            raise ToolFailure(
                "invalid_args", "Unknown node ID. Find it with graph_lookup"
            )
        return self.nodes[node_id]


def _graph() -> Graph:
    try:
        with (REPO / "site/graph.json").open("rb") as graph:
            data = graph.read(MAX_GRAPH_BYTES + 1)
    except OSError as error:
        raise ToolFailure(
            "permanent", "Graph unavailable. Run just docs-build first"
        ) from error
    if len(data) > MAX_GRAPH_BYTES:
        raise ToolFailure("permanent", "The graph exceeds the size limit")
    try:
        document = json.loads(data)
        sha = document["built_at_commit"]
        if not SHA.fullmatch(sha) or document["directed"] is not True:
            raise ValueError("expected a directed, commit-pinned graph")
        nodes: dict[str, Node] = {}
        for node in document["nodes"]:
            path = node["source_file"]
            if _source_path(path):
                nodes[node["id"]] = {
                    "id": node["id"],
                    "label": node["label"],
                    "path": path,
                    "location": node.get("source_location"),
                }
        edges: list[Edge] = [
            {
                "source": edge["source"],
                "target": edge["target"],
                "relation": edge["relation"],
                "path": edge.get("source_file"),
                "location": edge.get("source_location"),
                "confidence": edge.get("confidence"),
            }
            for edge in document["links"]
            if edge["source"] in nodes and edge["target"] in nodes
        ]
    except (KeyError, TypeError, ValueError) as error:
        raise ToolFailure(
            "permanent", "Invalid graph. Rebuild it with just docs-build"
        ) from error
    return Graph(_commit(sha), nodes, edges)


@tool
def graph_lookup(symbol: str) -> dict:
    """Look up a symbol, node ID or source path in the locally built graph.
    Locations are discovery hints. Read the source at the returned commit.
    """
    term = symbol.strip().casefold()
    if not term or len(term) > 160:
        raise ToolFailure(
            "invalid_args", "Supply a symbol or file name of 1–160 characters"
        )
    graph = _graph()
    nodes = [
        node
        for node in graph.nodes.values()
        if any(term in node[key].casefold() for key in ("id", "label", "path"))
    ]
    nodes.sort(
        key=lambda node: (
            term not in (node["id"].casefold(), node["label"].casefold()),
            node["id"],
        )
    )
    return {"commit": graph.commit, "nodes": nodes[:MAX_HITS]}


@tool
def graph_calls(node_id: str) -> dict:
    """Find direct callers and callees of a graph node ID. Verify call sites
    with read_source using the edge's path and location at the graph commit.
    """
    graph = _graph()
    node = graph.require(node_id)
    calls = [edge for edge in graph.edges if edge["relation"] == "calls"]
    incoming = [edge for edge in calls if edge["target"] == node_id]
    outgoing = [edge for edge in calls if edge["source"] == node_id]
    return {
        "commit": graph.commit,
        "node": node,
        "incoming": incoming[:MAX_HITS],
        "outgoing": outgoing[:MAX_HITS],
    }


@tool
def graph_path(source: str, target: str) -> dict:
    """Find a shortest directed path of up to six edges between graph node IDs.
    Each edge includes its relation and any source location Graphify supplied.
    Use edge locations to verify connections against the committed source.
    """
    graph = _graph()
    graph.require(source)
    graph.require(target)
    outgoing: dict[str, list[Edge]] = {}
    for edge in graph.edges:
        outgoing.setdefault(edge["source"], []).append(edge)
    pending: deque[tuple[str, list[Edge]]] = deque([(source, [])])
    visited = {source}
    while pending:
        node, path = pending.popleft()
        if node == target:
            return {
                "commit": graph.commit,
                "nodes": [
                    graph.nodes[source],
                    *(graph.nodes[e["target"]] for e in path),
                ],
                "edges": path,
            }
        if len(path) < 6:
            for edge in outgoing.get(node, ()):
                next_node = edge["target"]
                if next_node not in visited:
                    visited.add(next_node)
                    pending.append((next_node, [*path, edge]))
    return {"commit": graph.commit, "nodes": [], "edges": []}
