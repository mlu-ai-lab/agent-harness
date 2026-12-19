"""Coverage hashes per part of a covered file (ADR 0123, M1 retro item 4).

`just formal sync` records one sha256 per part of each covered file under
models/coverage/. Every line of the file is in one part, so any edit leaves a
stale part; two branches that edit different parts merge without a conflict.
"""

import importlib.util
import subprocess
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / ".claude/skills/formal-verify/scripts/formal.py"

SOURCE = '''"""A covered module."""

from contract.rows import (
    Alpha,
    Beta,
    Gamma,
)
import os

LIMIT = 3  # a constant
a = 1; b = 2


def one():
    return 1


# A comment above two.
@decorator
def two():
    return 2


class Store:
    """A store."""

    SCHEMA = "x"

    def get(self):
        return 1

    @property
    def size(self):
        return 2

    def put(self):
        return 3


class Empty: pass
# trailing comment
'''


def load():
    spec = importlib.util.spec_from_file_location("formal_under_test", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def formal(tmp_path, monkeypatch):
    module = load()
    (tmp_path / "models").mkdir()
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg/store.py").write_text(SOURCE)
    (tmp_path / "pkg/other.py").write_text("X = 1\n")
    monkeypatch.setattr(module, "REPO", tmp_path)
    monkeypatch.setattr(module, "MODELS", tmp_path / "models")
    module.sync(["pkg/store.py", "pkg/other.py"])
    return module


def git(root, *args):
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
        cwd=root,
        check=True,
        capture_output=True,
    )


def edit(path: Path, old: str, new: str) -> None:
    text = path.read_text()
    assert text.count(old) == 1
    path.write_text(text.replace(old, new))


def test_parts_are_named_by_what_they_define():
    names = [name for name, _ in load().parts(SOURCE)]
    assert names == [
        "<doc>",
        "from contract.rows",
        "from contract.rows import Alpha",
        "from contract.rows import Beta",
        "from contract.rows import Gamma",
        "import os",
        "LIMIT",
        "a",
        "one",
        "two",
        "Store",
        "Store.<doc>",
        "Store.SCHEMA",
        "Store.get",
        "Store.size",
        "Store.put",
        "Empty",
    ]


@pytest.mark.parametrize(
    "source",
    [
        SOURCE,
        SOURCE.replace("\n", "\r\n"),
        "",
        "# only a comment\n",
        "def broken(:\n",
        "x = 1\ny = 2",
        "x = 1\n\x0c\ny = 2\n",
        "def f(): pass\ndef f(): pass\n",
    ],
)
def test_parts_join_back_to_the_file(source):
    formal = load()
    found = formal.parts(source)
    assert "".join(text for _, text in found) == source
    assert len({name for name, _ in found}) == len(found)


def test_every_covered_file_splits_into_parts_that_join_back():
    formal = load()
    assert formal.covered(), "no covered files under models/coverage/"
    for name in formal.covered():
        source = (ROOT / name).read_text()
        assert "".join(text for _, text in formal.parts(source)) == source, name


def test_any_edit_to_any_line_is_stale(formal, tmp_path):
    path = tmp_path / "pkg/store.py"
    lines = SOURCE.splitlines(keepends=True)
    for i in range(len(lines)):
        path.write_text(
            "".join([*lines[:i], lines[i].rstrip("\n") + " \n", *lines[i + 1 :]])
        )
        assert formal.stale(), f"an edit to line {i + 1} went unseen"
    path.write_text(SOURCE)
    assert formal.stale() == []


def test_stale_names_the_parts_that_moved(formal, tmp_path):
    edit(tmp_path / "pkg/store.py", "return 3", "return 4")
    edit(tmp_path / "pkg/store.py", "def one():", "def uno():")
    (tmp_path / "pkg/other.py").unlink()
    assert formal.stale() == [
        "pkg/other.py (missing)",
        "pkg/store.py (Store.put, one, uno)",
    ]


def test_sync_is_stable_and_records_one_sorted_line_per_part(formal, tmp_path):
    record = tmp_path / "models/coverage/pkg/store.py.toml"
    once = record.read_text()
    assert formal.sync() == []
    assert record.read_text() == once
    entries = [line for line in once.splitlines() if line and not line.startswith("#")]
    keys = list(tomllib.loads(once))
    assert keys == sorted(keys)
    assert len(entries) == len(keys) == len(load().parts(SOURCE))
    assert "\n\n".join(entries) in once  # a blank line between parts


def test_sync_reports_what_moved_and_what_it_started_covering(formal, tmp_path):
    edit(tmp_path / "pkg/store.py", "        return 2", "        return 5")
    (tmp_path / "pkg/new.py").write_text("Y = 2\n")
    assert formal.sync(["pkg/new.py"]) == [
        "pkg/store.py (Store.size)",
        "pkg/new.py (new)",
    ]
    assert formal.covered() == ["pkg/new.py", "pkg/other.py", "pkg/store.py"]
    assert formal.stale() == []


def test_sync_refuses_a_covered_file_that_is_gone(formal, tmp_path):
    (tmp_path / "pkg/other.py").unlink()
    with pytest.raises(SystemExit, match=r"pkg/other\.py"):
        formal.sync()


def branches(formal, root, *edits):
    """Commit the synced base, then one branch per (old, new) edit of store.py, synced."""
    git(root, "init", "-q", "-b", "main")
    git(root, "add", ".")
    git(root, "commit", "-qm", "base")
    for i, (old, new) in enumerate(edits):
        git(root, "switch", "-q", "-c", f"b{i}", "main")
        edit(root / "pkg/store.py", old, new)
        formal.sync()
        git(root, "commit", "-qam", f"b{i}")
    git(root, "switch", "-q", "b0")


@pytest.mark.parametrize(
    "edits",
    [
        # two methods of one class
        (
            ("return 1\n\n    @property", "return 10\n\n    @property"),
            ("return 3", "return 30"),
        ),
        # a name added to one long import at two places
        (
            ("    Alpha,\n", "    Aardvark,\n    Alpha,\n"),
            ("    Gamma,\n", "    Gamma,\n    Zeta,\n"),
        ),
        # a new function, and an edit to another one
        (
            ("\n\nclass Empty", "\n\ndef three():\n    return 3\n\n\nclass Empty"),
            ("return 1\n\n\n#", "return 11\n\n\n#"),
        ),
        # a class's docstring and one of its attributes
        (('"""A store."""', '"""A store, kept."""'), ('SCHEMA = "x"', 'SCHEMA = "y"')),
    ],
    ids=["two-methods", "one-import", "add-and-edit", "doc-and-attribute"],
)
def test_branches_that_edit_different_parts_merge_cleanly(formal, tmp_path, edits):
    branches(formal, tmp_path, *edits)
    git(tmp_path, "merge", "-q", "b1", "-m", "merge")
    assert formal.stale() == []


def test_branches_that_edit_one_part_conflict_there_as_their_code_does(
    formal, tmp_path
):
    branches(
        formal,
        tmp_path,
        ("return 1\n\n    @property", "return 10\n\n    @property"),
        ("def get(self):", "def get(self, key=None):"),
    )
    merge = subprocess.run(
        [
            "git",
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@t",
            "merge",
            "-q",
            "b1",
            "-m",
            "m",
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
    )
    assert merge.returncode != 0
    assert "models/coverage/pkg/store.py.toml" in merge.stdout


def test_verdict_reports_final_distinct_state_count():
    # Excerpt from TLC 1.8.0, via just formal tlc ledger.
    output = (
        "Progress(12) at 2026-12-18 02:34:13: 7,066 states generated (7,066 s/min), "
        "4,341 distinct states found (4,341 ds/min), 1,622 states left on queue.\n"
        "Model checking completed. No error has been found.\n"
        "  Estimates of the probability that TLC did not check all reachable states\n"
        "  because two distinct states had the same fingerprint:\n"
        "  calculated (optimistic):  val = 8.5E-10\n"
        "  based on the actual fingerprints:  val = 1.1E-9\n"
        "250764 states generated, 125318 distinct states found, 0 states left on queue.\n"
        "The depth of the complete state graph search is 28.\n"
    )

    assert load().verdict(output) == ("holds", "125318")


def test_formal_loads_checks_and_mutants_from_each_specs_own_file():
    formal = load()
    config = formal._load()
    checks_by_spec = {}
    mutants_by_spec = {}
    for spec_path in formal.MODELS.glob("*.tla"):
        spec = spec_path.stem
        # X10 also reads the CostCap checks directly from the original path.
        filename = "checks.toml" if spec == "CostCap" else f"{spec}.toml"
        manifest = tomllib.loads((formal.MODELS / filename).read_text())
        assert {check["spec"] for check in manifest["check"]} == {spec}
        names = {check["name"] for check in manifest["check"]}
        assert {mutant["check"] for mutant in manifest["mutant"]} <= names
        assert config["temporal"].get(spec, []) == manifest.get("temporal", {}).get(
            spec, []
        )
        checks_by_spec.update((check["name"], check) for check in manifest["check"])
        mutants_by_spec.update(
            (mutant["name"], mutant) for mutant in manifest["mutant"]
        )

    assert {check["name"]: check for check in config["check"]} == checks_by_spec
    assert {mutant["name"]: mutant for mutant in config["mutant"]} == mutants_by_spec


@pytest.mark.parametrize(("override", "heap"), [(None, "2g"), ("512m", "512m")])
def test_tlc_sets_max_heap(monkeypatch, override, heap):
    formal = load()
    monkeypatch.setattr(formal, "install", lambda: (Path("java"), Path("tlc.jar")))
    if override is None:
        monkeypatch.delenv("FORMAL_TLC_HEAP", raising=False)
    else:
        monkeypatch.setenv("FORMAL_TLC_HEAP", override)

    def run(argv, **kwargs):
        assert [arg for arg in argv if arg.startswith("-Xmx")] == [f"-Xmx{heap}"]
        assert argv.index(f"-Xmx{heap}") < argv.index("tlc2.TLC")
        return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

    monkeypatch.setattr(formal.subprocess, "run", run)
    formal.tlc({"spec": "Ledger", "constants": {}}, [], [], "")


def test_install_uses_the_pinned_jar_when_an_older_jar_is_cached(tmp_path, monkeypatch):
    formal = load()
    monkeypatch.setattr(formal, "HOME", tmp_path)
    monkeypatch.setattr(formal.platform, "system", lambda: "Linux")
    monkeypatch.setattr(formal.platform, "machine", lambda: "x86_64")
    (tmp_path / f"{formal.JRE}-jre-linux-x64").mkdir()
    old_jar = tmp_path / "tla2tools-1.8.0.jar"
    old_jar.write_bytes(b"previous release asset")
    downloads = []

    def download(url, digest, dest):
        downloads.append((url, digest))
        dest.write_bytes(b"pinned release asset")

    monkeypatch.setattr(formal, "_download", download)
    _, jar = formal.install()

    assert jar.read_bytes() == b"pinned release asset"
    assert old_jar.read_bytes() == b"previous release asset"
    assert formal.install()[1] == jar
    assert downloads == [formal.TLA_JAR]
