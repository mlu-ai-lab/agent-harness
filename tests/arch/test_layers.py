"""G5: the layer rule (D1, ADR 0065), checked by `lint-imports` in `just check`."""

import re
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
PACKAGES = ("kernel", "contract", "features", "ports", "runtimes", "agents")
# Highest first, as import-linter lists layers; `|` makes siblings independent.
LAYERS = [{"agents"}, {"runtimes"}, {"features", "ports"}, {"contract"}, {"kernel"}]
LINT_IMPORTS = [
    str(Path(sys.executable).parent / "lint-imports"),
    "--no-cache",
    "--no-logo",
]


def lint_imports(cwd):
    return subprocess.run(
        LINT_IMPORTS, cwd=cwd, capture_output=True, text=True, check=False
    )


def recipe(name):
    """The header and body lines of one `justfile` recipe."""
    lines = (ROOT / "justfile").read_text().splitlines()
    start = next(i for i, line in enumerate(lines) if re.match(rf"{name}\b.*:", line))
    body = []
    for line in lines[start + 1 :]:
        if not line.startswith((" ", "\t")):
            break
        body.append(line.strip())
    return lines[start], body


def test_G5_just_check_runs_lint_imports():
    header, _ = recipe("check")
    dependencies = header.split(":", 1)[1].split()
    assert any(
        "uv run lint-imports" in line for dep in dependencies for line in recipe(dep)[1]
    ), "`just check` must run `uv run lint-imports` through one of its recipes"


def test_G5_contract_covers_exactly_the_six_packages_in_order():
    config = tomllib.loads((ROOT / "pyproject.toml").read_text())["tool"][
        "importlinter"
    ]
    assert sorted(config["root_packages"]) == sorted(PACKAGES)
    [contract] = config["contracts"]
    assert contract["type"] == "layers"
    layers = [
        {part.strip() for part in layer.split("|")} for layer in contract["layers"]
    ]
    assert layers == LAYERS
    assert not {"containers", "ignore_imports", "exhaustive_ignores"} & contract.keys()


def test_G5_lint_imports_passes_on_the_tree():
    result = lint_imports(ROOT)
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize(
    ("module", "imported"),
    [("ports", "agents"), ("features", "ports")],
    ids=["port-imports-agents", "feature-imports-ports"],
)
def test_G5_an_import_against_the_order_fails(tmp_path, module, imported):
    for package in PACKAGES:
        shutil.copytree(
            ROOT / package,
            tmp_path / package,
            ignore=shutil.ignore_patterns("__pycache__"),
        )
    shutil.copy(ROOT / "pyproject.toml", tmp_path)
    (tmp_path / module / "_probe.py").write_text(f"import {imported}\n")
    result = lint_imports(tmp_path)
    assert result.returncode != 0
    assert f"{module}._probe" in result.stdout
