"""Resolve learning guide links to the source tree used for the MkDocs build.

Use ordinary relative Markdown links for GitHub. Add a "symbol:Class.method"
link title for a Python definition. Follow each fenced excerpt with a
"View on GitHub" link using that title to link to the excerpt's exact lines.
"""

import ast
import re
import subprocess
from pathlib import Path
from textwrap import dedent
from urllib.parse import quote, unquote, urlsplit

REPO = Path(__file__).resolve().parent.parent
GITHUB = "https://github.com/mlu-ai-lab/agent-harness"
ADR = re.compile(r"\bADR[ -]+(\d{4})\b")
LINK = re.compile(
    r'(?P<label>\[[^\]\n]+\])\((?P<url>[^\s)]+)(?: "symbol:(?P<symbol>[\w.]+)")?\)'
)
SITE_ASSETS = {"architecture.html", "graph.html", "graph.json"}
FENCE = re.compile(r"(^```\w*\n)(.*?)(^```[ \t]*$)", re.MULTILINE | re.DOTALL)


def symbol_lines(source: str, symbol: str) -> tuple[int, int]:
    scope: ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef = (
        ast.parse(source)
    )
    for name in symbol.split("."):
        matches = [
            node
            for node in scope.body
            if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
            and node.name == name
        ]
        if not matches:
            raise ValueError(f"missing symbol {symbol}")
        scope = matches[-1]  # Link to the implementation after any overloads.
    assert isinstance(scope, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
    assert scope.end_lineno is not None
    first = min((d.lineno for d in scope.decorator_list), default=scope.lineno)
    return first, scope.end_lineno


def excerpt_lines(source: str, first: int, last: int, snippet: str) -> tuple[int, int]:
    lines = source.splitlines(keepends=True)
    size = len(snippet.splitlines())
    matches = [
        i
        for i in range(first, last - size + 2)
        if dedent("".join(lines[i - 1 : i + size - 1])).strip() == snippet.strip()
    ]
    if len(matches) != 1:
        raise ValueError(
            "snippet must match exactly one excerpt within the cited symbol"
        )
    return matches[0], matches[0] + size - 1


def render(
    markdown: str,
    page: Path,
    repo: Path,
    sha: str,
    *,
    site_urls: dict[Path, str] | None = None,
) -> str:
    adr_numbers = {p.name.split("-", 1)[0] for p in (repo / "docs/adr").glob("*.md")}

    def replace(match: re.Match[str], snippet: str | None = None) -> str:
        url = urlsplit(match["url"])
        symbol = match["symbol"]
        if url.scheme or url.netloc or not url.path:
            if symbol or snippet is not None:
                raise ValueError("a symbol citation needs a relative source file")
            return match[0]
        target = (page.parent / unquote(url.path)).resolve()
        if (
            not symbol
            and target.parent == repo / "docs/learn"
            and target.name in SITE_ASSETS
        ):
            return match[0]
        if not target.is_relative_to(repo) or not target.exists():
            raise ValueError(f"missing path {url.path}")

        fragment = url.fragment
        if symbol:
            source = target.read_text(encoding="utf-8")
            first, last = symbol_lines(source, symbol)
            if snippet is not None:
                first, last = excerpt_lines(source, first, last, snippet)
            fragment = f"L{first}-L{last}" if first != last else f"L{first}"
        elif target.is_relative_to(repo / "docs/learn"):
            if site_urls is None:
                return match[0]
            if target not in site_urls:
                raise ValueError(f"missing site page {url.path}")
            query = f"?{url.query}" if url.query else ""
            anchor = f"#{fragment}" if fragment else ""
            return f"{match['label']}({site_urls[target]}{query}{anchor})"

        kind = "tree" if target.is_dir() else "blob"
        path = quote(target.relative_to(repo).as_posix())
        anchor = f"#{fragment}" if fragment else ""
        return f"{match['label']}({GITHUB}/{kind}/{sha}/{path}{anchor})"

    def prose(text: str) -> str:
        for number in ADR.findall(text):
            if number not in adr_numbers:
                raise ValueError(f"missing ADR {number}")
        return LINK.sub(replace, text)

    try:
        blocks = []
        end = 0
        for fence in FENCE.finditer(markdown):
            after = markdown[fence.end() :]
            citation = LINK.match(
                markdown, fence.end() + len(after) - len(after.lstrip())
            )
            if (
                citation is None
                or citation["label"] != "[View on GitHub]"
                or not citation["symbol"]
            ):
                raise ValueError("snippet needs a View on GitHub link with a symbol")
            blocks.extend(
                (
                    prose(markdown[end : fence.start()]),
                    markdown[fence.start() : citation.start()],
                    replace(citation, fence[2]),
                )
            )
            end = citation.end()
        blocks.append(prose(markdown[end:]))
        return "".join(blocks)
    except ValueError as error:
        raise ValueError(f"{page.relative_to(repo)}: {error}") from error


def revision() -> str:
    return subprocess.check_output(
        ["git", "rev-parse", "HEAD"], cwd=REPO, text=True
    ).strip()


def on_page_markdown(markdown: str, *, page, **_kwargs: object) -> str:
    return render(markdown, REPO / "docs/learn" / page.file.src_uri, REPO, revision())
