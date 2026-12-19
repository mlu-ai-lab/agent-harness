"""Build the standalone diagram assets for the learning guide."""

import io
import json
import re
import subprocess
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import quote, urljoin
from urllib.request import urlopen
from zipfile import ZipFile

from scripts.learn_links import GITHUB, REPO, render, revision

ARCHIFY_VERSION = "3.3.3"
ARCHIFY_SHA256 = "2a03c40b9038e40108b92afa551c4934e5dd395aa27f0556d01223eb367ba4c3"


def architecture_spec(spec: dict, repo: Path, sha: str) -> dict:
    spec["meta"]["repository"]["revision"] = sha
    for component in spec["components"]:
        sources = []
        for source in component.get("sources", []):
            if (repo / source["path"]).exists():
                # The original ranges describe the historical checkout. Use file
                # links for the curated diagram and live line links in Graphify.
                sources.append(
                    {
                        key: value
                        for key, value in source.items()
                        if key not in {"line", "end_line"}
                    }
                )
        if sources:
            component["sources"] = sources
        else:
            component.pop("sources", None)
    return spec


def build_architecture(work: Path, sha: str) -> Path:
    url = f"https://github.com/tt-a1i/archify/releases/download/v{ARCHIFY_VERSION}/archify.zip"
    with urlopen(url, timeout=60) as response:
        archive = response.read()
    if sha256(archive).hexdigest() != ARCHIFY_SHA256:
        raise ValueError("Archify release checksum mismatch")
    with ZipFile(io.BytesIO(archive)) as bundle:
        bundle.extractall(work)

    spec = json.loads((REPO / "docs/architecture.archify.json").read_text())
    source = work / "architecture.archify.json"
    source.write_text(json.dumps(architecture_spec(spec, REPO, sha)))
    output = work / "architecture.html"
    subprocess.run(
        [
            "node",
            str(work / "archify/bin/archify.mjs"),
            "render",
            "architecture",
            str(source),
            str(output),
            "--repo-root",
            str(REPO),
        ],
        check=True,
    )
    return output


def source_url(path: str, location: str | None, sha: str) -> str:
    anchor = location or "L1"
    if anchor.isdecimal():
        anchor = "L" + anchor
    if not re.fullmatch(r"L[1-9][0-9]*(?:-L[1-9][0-9]*)?", anchor):
        raise ValueError(f"Unexpected Graphify location in {path}: {location}")
    plain = "?plain=1" if path.endswith(".md") else ""
    return f"{GITHUB}/blob/{sha}/{quote(path)}{plain}#{anchor}"


def build_graph(work: Path, sha: str) -> tuple[Path, Path]:
    from graphify.build import build_from_json  # ty: ignore[import-not-found]
    from graphify.export import to_json  # ty: ignore[import-not-found]
    from graphify.exporters.html_large import to_large_html  # ty: ignore[import-not-found]
    from graphify.extract import extract  # ty: ignore[import-not-found]

    tracked = subprocess.check_output(
        ["git", "ls-files", "-z", "--", "*.py", "*.md", ":!reference/**"],
        cwd=REPO,
        text=True,
    )
    paths = set(tracked.split("\0")) - {""}
    extraction = extract(
        [REPO / path for path in sorted(paths)],
        root=REPO,
        cache_root=work,
        parallel=False,
    )
    graph = build_from_json(extraction, directed=True, root=REPO)
    # Graphify also emits synthetic and out-of-tree references. The published
    # map keeps nodes with a source file in this checkout.
    graph.remove_nodes_from(
        [
            node
            for node, data in graph.nodes(data=True)
            if data.get("source_file") not in paths
        ]
    )
    if not graph or not graph.number_of_edges():
        raise ValueError("Graphify returned an empty code map")

    # Group by repository area so the map uses the same layer names as the guide.
    groups: dict[str, list[str]] = {}
    for node, data in graph.nodes(data=True):
        path = data["source_file"]
        data["url"] = source_url(path, data.get("source_location"), sha)
        parts = Path(path).parts
        depth = 2 if parts[0] in {"docs", "tests"} else 1
        area = "/".join(parts[: min(depth, len(parts) - 1)]) or "Repository"
        groups.setdefault(area, []).append(node)
    communities = dict(enumerate(groups.values()))
    labels = dict(enumerate(groups))

    graph_json = work / "graph.json"
    graph_html = work / "graph.html"
    if not to_json(
        graph,
        communities,
        str(graph_json),
        built_at_commit=sha,
        community_labels=labels,
    ):
        raise ValueError("Graphify did not write graph.json")

    # The pinned Canvas exporter renders a source string in its node inspector.
    # Feed it the GitHub URL for this view and turn that field into a link.
    for _, data in graph.nodes(data=True):
        data["source_file"] = data["url"]
    if not to_large_html(
        graph,
        communities,
        str(graph_html),
        community_labels=labels,
        title="Agent Harness",
    ):
        raise ValueError("Graphify did not write graph.html")
    html = graph_html.read_text(encoding="utf-8")
    source_field = "add('Source:', source);"
    if html.count(source_field) != 1:
        raise ValueError("Graphify's source inspector changed")
    graph_html.write_text(
        html.replace(
            source_field,
            """const sourceLink = document.createElement('a');
    sourceLink.href = source;
    sourceLink.textContent = 'View source on GitHub';
    sourceLink.style.color = 'inherit';
    box.append(sourceLink);""",
        ),
        encoding="utf-8",
    )
    return graph_html, graph_json


def on_files(files, *, config):
    from mkdocs.structure.files import File  # ty: ignore[import-not-found]

    sha = revision()
    llms = REPO / "llms.txt"
    site_urls = {
        (REPO / "docs/learn" / page.src_uri).resolve(): urljoin(
            config.site_url, page.url
        )
        for page in files.documentation_pages()
    }
    published_index = render(
        llms.read_text(encoding="utf-8"), llms, REPO, sha, site_urls=site_urls
    )
    with TemporaryDirectory(prefix="harness-diagrams-") as directory:
        work = Path(directory)
        diagrams = (build_architecture(work, sha), *build_graph(work, sha))
        for asset in diagrams:
            files.append(File.generated(config, asset.name, content=asset.read_bytes()))
    files.append(File.generated(config, llms.name, content=published_index))
    return files
