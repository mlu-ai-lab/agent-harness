import json
import subprocess
from pathlib import Path

import pytest

from examples.repo_qa import tools
from kernel.effects import ToolFailure


@pytest.fixture
def snapshot(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, str]:
    def git(*args: str) -> str:
        return subprocess.check_output(["git", *args], cwd=tmp_path, text=True).strip()

    git("init", "-q")
    git("config", "user.email", "test@example.org")
    git("config", "user.name", "Test")
    guide = tmp_path / "docs/learn"
    guide.mkdir(parents=True)
    (guide / "guide.md").write_text("First line\nA cost cap bounds each run.\n")
    (tmp_path / "prd.md").write_text("The cost cap is checked before dispatch.\n")
    (tmp_path / "GLOSSARY.md").symlink_to("prd.md")
    code = tmp_path / "kernel"
    code.mkdir()
    (code / "loop.py").write_text("def caller():\n    callee()\n")
    git("add", ".")
    git("commit", "-qm", "Example snapshot")
    sha = git("rev-parse", "HEAD")
    (guide / "guide.md").write_text("Uncommitted change.\n")
    monkeypatch.setattr(tools, "REPO", tmp_path)
    return tmp_path, sha


def test_search_and_read_committed_evidence(snapshot: tuple[Path, str]) -> None:
    _, sha = snapshot
    hits = tools.search_docs("COST CAP")
    assert hits == {
        "commit": sha,
        "matches": [
            {
                "path": "docs/learn/guide.md",
                "line": 2,
                "text": "A cost cap bounds each run.",
            },
            {
                "path": "prd.md",
                "line": 1,
                "text": "The cost cap is checked before dispatch.",
            },
        ],
    }
    read = tools.read_source("docs/learn/guide.md", 1, 2, commit=sha)
    assert read == {
        "commit": sha,
        "path": "docs/learn/guide.md",
        "start": 1,
        "end": 2,
        "lines": ["First line", "A cost cap bounds each run."],
    }
    assert tools.search_docs("Uncommitted")["matches"] == []


def test_guide_search_can_find_matches_after_the_adr_hit_limit(
    snapshot: tuple[Path, str],
) -> None:
    root, _ = snapshot
    adrs = root / "docs/adr"
    adrs.mkdir()
    for number in range(tools.MAX_HITS):
        (adrs / f"{number:04d}.md").write_text("A cost cap also appears here.\n")
    subprocess.run(["git", "add", "docs/adr"], cwd=root, check=True)
    subprocess.run(["git", "commit", "-qm", "Add ADRs"], cwd=root, check=True)

    assert len(tools.search_docs("cost cap")["matches"]) == tools.MAX_HITS
    assert tools.search_docs("cost cap", scope="guide")["matches"] == [
        {
            "path": "docs/learn/guide.md",
            "line": 2,
            "text": "A cost cap bounds each run.",
        }
    ]


def test_search_code_finds_committed_symbols_without_a_graph(
    snapshot: tuple[Path, str],
) -> None:
    root, sha = snapshot
    (root / "kernel/loop.py").write_text("def caller():\n    different_callee()\n")
    assert tools.search_code("CALLEE", commit=sha) == {
        "commit": sha,
        "matches": [{"path": "kernel/loop.py", "line": 2, "text": "    callee()"}],
    }
    assert tools.search_code("different_callee")["matches"] == []
    assert tools.search_code("cost cap")["matches"] == []


def test_read_source_can_read_a_window_with_unknown_end(
    snapshot: tuple[Path, str],
) -> None:
    _, sha = snapshot
    assert tools.read_source("docs/learn/guide.md", start=2, commit=sha) == {
        "commit": sha,
        "path": "docs/learn/guide.md",
        "start": 2,
        "end": 2,
        "lines": ["A cost cap bounds each run."],
    }
    with pytest.raises(ToolFailure, match="The file has 2 lines"):
        tools.read_source("docs/learn/guide.md", start=3, commit=sha)


def test_default_read_window_is_bounded(snapshot: tuple[Path, str]) -> None:
    root, _ = snapshot
    (root / "docs/learn/guide.md").write_text("Guide content\n" * 100)
    subprocess.run(["git", "add", "docs/learn/guide.md"], cwd=root, check=True)
    subprocess.run(["git", "commit", "-qm", "Extend guide"], cwd=root, check=True)

    read = tools.read_source("docs/learn/guide.md", start=10)
    assert read["start"] == 10
    assert read["end"] == 34
    assert len(read["lines"]) == 25


@pytest.mark.parametrize(
    ("path", "start", "end", "commit"),
    [
        ("docs/learn/../../prd.md", 1, 1, "HEAD"),
        ("GLOSSARY.md", 1, 1, "HEAD"),
        (".git/config", 1, 1, "HEAD"),
        ("kernel/loop.py", 0, 1, "HEAD"),
        ("kernel/loop.py", 1, 3, "HEAD"),
        ("kernel/loop.py", 1, 1, "HEAD~1"),
        ("kernel/loop.py", 1, 1, "--help"),
    ],
)
def test_read_rejects_unsafe_or_inexact_evidence(
    snapshot: tuple[Path, str], path: str, start: int, end: int, commit: str
) -> None:
    with pytest.raises(ToolFailure):
        tools.read_source(path, start, end, commit=commit)


def test_graph_uses_directed_edges_and_exposes_source_snapshot(
    snapshot: tuple[Path, str],
) -> None:
    root, sha = snapshot
    (root / "site").mkdir()
    (root / "site/graph.json").write_text(
        json.dumps(
            {
                "built_at_commit": sha,
                "directed": True,
                "nodes": [
                    {
                        "id": name,
                        "label": name,
                        "source_file": "kernel/loop.py",
                        "source_location": f"L{line}",
                    }
                    for line, name in enumerate(("caller", "callee"), 1)
                ],
                "links": [
                    {"source": "caller", "target": "callee", "relation": "calls"}
                ],
            }
        )
    )
    assert tools.graph_lookup("callee")["commit"] == sha
    assert tools.graph_calls("caller")["outgoing"][0]["target"] == "callee"
    assert tools.graph_calls("callee")["incoming"][0]["source"] == "caller"
    path = tools.graph_path("caller", "callee")
    assert [node["id"] for node in path["nodes"]] == ["caller", "callee"]
    assert [edge["relation"] for edge in path["edges"]] == ["calls"]
    assert tools.graph_path("callee", "caller")["nodes"] == []


def test_missing_graph_suggests_build(snapshot: tuple[Path, str]) -> None:
    with pytest.raises(ToolFailure, match="just docs-build"):
        tools.graph_lookup("caller")
