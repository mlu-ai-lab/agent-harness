from pathlib import Path

import pytest

from scripts.learn_links import LINK, REPO, render

GITHUB = "https://github.com/mlu-ai-lab/agent-harness"
SHA = "a" * 40


def test_references_keep_site_links_and_pin_repo_links(tmp_path: Path) -> None:
    docs = tmp_path / "docs"
    learn = docs / "learn"
    learn.mkdir(parents=True)
    (learn / "why.md").touch()
    (docs / "adr").mkdir()
    (docs / "adr/0018-example.md").touch()
    (tmp_path / "example.py").write_text(
        'class Agent:\n    @staticmethod\n    def name():\n        return "example"\n'
    )
    source = (
        "[Home](why.md#what) · [ADR 0018](../adr/0018-example.md)\n"
        '[name](../../example.py "symbol:Agent.name")\n'
        "\n```python\n"
        'return "example"\n'
        "```\n\n"
        '[View on GitHub](../../example.py "symbol:Agent.name")\n'
        "[External](https://example.org)\n"
    )

    assert render(source, learn / "faq.md", tmp_path, SHA) == (
        f"[Home](why.md#what) · [ADR 0018]({GITHUB}/blob/{SHA}/docs/adr/0018-example.md)\n"
        f"[name]({GITHUB}/blob/{SHA}/example.py#L2-L4)\n"
        "\n```python\n"
        'return "example"\n'
        "```\n\n"
        f"[View on GitHub]({GITHUB}/blob/{SHA}/example.py#L4)\n"
        "[External](https://example.org)\n"
    )


@pytest.mark.parametrize(
    ("source", "message"),
    [
        ("[Gone](missing.md)", "missing path missing.md"),
        ("ADR 9999", "missing ADR 9999"),
        ('[Gone](code.py "symbol:gone")', "missing symbol gone"),
        (
            '```python\npass\n```\n\n[View on GitHub](code.py "symbol:present")',
            "snippet",
        ),
    ],
)
def test_bad_references_fail_the_build(
    tmp_path: Path, source: str, message: str
) -> None:
    (tmp_path / "code.py").write_text("def present():\n    return 1\n")
    page = tmp_path / "page.md"
    with pytest.raises(ValueError, match=message):
        render(source, page, tmp_path, SHA)


def test_published_index_links_to_built_pages(tmp_path: Path) -> None:
    learn = tmp_path / "docs/learn"
    learn.mkdir(parents=True)
    (learn / "index.md").touch()
    (learn / "architecture.md").touch()
    (tmp_path / "README.md").touch()
    site = "https://mlu-ai-lab.github.io/agent-harness/"
    source = (
        "[Home](docs/learn/index.md)\n"
        "[Layers](docs/learn/architecture.md#layers)\n"
        f"[Graph data]({site}graph.json)\n"
        "[Readme](README.md)\n"
    )

    assert render(
        source,
        tmp_path / "llms.txt",
        tmp_path,
        SHA,
        site_urls={
            learn / "index.md": site,
            learn / "architecture.md": site + "architecture/",
        },
    ) == (
        f"[Home]({site})\n"
        f"[Layers]({site}architecture/#layers)\n"
        f"[Graph data]({site}graph.json)\n"
        f"[Readme]({GITHUB}/blob/{SHA}/README.md)\n"
    )


def test_learning_guide_index_lists_every_page() -> None:
    index = (REPO / "llms.txt").read_text(encoding="utf-8")
    guide = index.split("## Learning guide\n", 1)[1].split("\n## ", 1)[0]
    indexed_paths = {match["url"] for match in LINK.finditer(guide)}
    page_paths = {
        page.relative_to(REPO).as_posix()
        for page in (REPO / "docs/learn").rglob("*.md")
    }

    assert page_paths <= indexed_paths
