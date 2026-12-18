"""The glossary: one file per term under docs/glossary/<section>/ (ADR 0123).

    glossary.py          print the whole glossary: GLOSSARY.md's sections in order, terms A to Z
    glossary.py check    every section listed in GLOSSARY.md and every term file well formed

A term file is the term's block, `**Term**:` then its lines, no blank line, named
after the term in lower case with each run of other characters as one `-`.
Two branches that add different terms add different files, so they never conflict.
"""

import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
INDEX = "GLOSSARY.md"
TERMS = Path("docs/glossary")
_SECTION = re.compile(r"^- \[(?P<title>[^\]]+)\]\(docs/glossary/(?P<slug>[^/)]+)/\)$")
_TERM = re.compile(r"\*\*(?P<term>[^*\n]+)\*\*:\n")


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


def sections() -> list[tuple[str, str]]:
    """(title, slug) for each `- [Title](docs/glossary/slug/)` line of GLOSSARY.md, in order."""
    lines = (REPO / INDEX).read_text().splitlines()
    return [(m["title"], m["slug"]) for m in map(_SECTION.match, lines) if m]


def terms(section: str) -> list[tuple[str, str]]:
    """(term, block) for each term file in a section, A to Z by term."""
    found = []
    for path in sorted((REPO / TERMS / section).glob("*.md")):
        text = path.read_text()
        match = _TERM.match(text)
        found.append((match["term"] if match else path.stem, text))
    return sorted(found, key=lambda t: t[0].casefold())


def problems() -> list[str]:
    found = []
    listed = sections()
    slugs = [s for _, s in listed]
    for title, s in listed:
        if s != slug(title):
            found.append(
                f"{INDEX}: section {title!r} should link docs/glossary/{slug(title)}/"
            )
    for s in sorted({s for s in slugs if slugs.count(s) > 1}):
        found.append(f"{INDEX}: section docs/glossary/{s}/ listed twice")
    root = REPO / TERMS
    dirs = {p.name for p in root.iterdir() if p.is_dir()} if root.is_dir() else set()
    for s in sorted(set(slugs) - dirs):
        found.append(f"{INDEX}: docs/glossary/{s}/ has no terms")
    for s in sorted(dirs - set(slugs)):
        found.append(f"docs/glossary/{s}/: not listed in {INDEX}")
    for extra in (
        sorted(p for p in root.iterdir() if p.is_file()) if root.is_dir() else []
    ):
        found.append(f"{extra.relative_to(REPO)}: terms go in a section's folder")
    seen: dict[str, Path] = {}
    for path in sorted(root.glob("*/*")) if root.is_dir() else []:
        name = path.relative_to(REPO)
        text = path.read_text() if path.suffix == ".md" else ""
        match = _TERM.match(text)
        if path.suffix != ".md" or match is None:
            found.append(f"{name}: should start `**Term**:` on its own line")
            continue
        if path.stem != slug(match["term"]):
            found.append(f"{name}: should be named {slug(match['term'])}.md")
        if not text.endswith("\n") or text.endswith("\n\n") or "\n\n" in text:
            found.append(f"{name}: one block, no blank line, ending in one newline")
        if path.stem in seen:
            found.append(f"{name}: {match['term']!r} is also {seen[path.stem]}")
        seen[path.stem] = name
    return found


def show() -> str:
    """The whole glossary as one Markdown page."""
    index = (REPO / INDEX).read_text()
    title, _, rest = index.partition("\n\n")
    intro = rest.partition("\n\n")[0]
    out = [title, intro]
    for heading, s in sections():
        out.append(f"## {heading}")
        out += [block.rstrip("\n") for _, block in terms(s)]
    return "\n\n".join(out) + "\n"


def main(argv: list[str]) -> int:
    if not argv:
        sys.stdout.write(show())
        return 0
    if argv == ["check"]:
        found = problems()
        print(
            "\n".join(found) or "glossary: every section and term file is well formed"
        )
        return 1 if found else 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
