from pathlib import Path

from scripts.learn_diagrams import architecture_spec, source_url
from scripts.learn_links import GITHUB, render

SHA = "a" * 40


def test_architecture_uses_current_files_without_reusing_old_line_numbers(
    tmp_path: Path,
) -> None:
    (tmp_path / "kernel").mkdir()
    (tmp_path / "kernel/agent.py").touch()
    spec = {
        "meta": {"repository": {"revision": "old"}},
        "components": [
            {
                "sources": [
                    {"path": "kernel/agent.py", "line": 278, "end_line": 320},
                    {"path": "kernel/moved.py", "line": 12},
                ]
            }
        ],
    }

    result = architecture_spec(spec, tmp_path, SHA)

    assert result["meta"]["repository"]["revision"] == SHA
    assert result["components"][0]["sources"] == [{"path": "kernel/agent.py"}]


def test_graph_source_links_pin_paths_and_lines() -> None:
    assert (
        source_url("docs/guide notes.md", "L12-L16", SHA)
        == f"{GITHUB}/blob/{SHA}/docs/guide%20notes.md?plain=1#L12-L16"
    )
    assert source_url("kernel/agent.py", None, SHA).endswith("/kernel/agent.py#L1")


def test_home_can_link_to_generated_diagram_assets(tmp_path: Path) -> None:
    page = tmp_path / "docs/learn/index.md"
    markdown = "[Layers](architecture.html) · [Code map](graph.html)"
    assert render(markdown, page, tmp_path, SHA) == markdown
