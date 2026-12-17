"""Ticket #156: `ports/harness.py` imports pydantic-ai-harness and checks its pin (ADR 0069)."""

import ast
import sys
from importlib.metadata import version
from pathlib import Path

import pytest

from ports import harness

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[2]


def test_pins_pydantic_ai_harness_0_82_and_pydantic_ai_2_82():
    assert harness.HARNESS_VERSION == "0.82.0"
    assert version("pydantic-ai-harness") == "0.82.0"
    assert version("pydantic-ai-slim") == "2.82.0"


def test_the_port_imports_pydantic_ai_harness_and_not_pydantic_ai():
    tree = ast.parse((ROOT / "ports" / "harness.py").read_text())
    tops = {
        name.split(".")[0]
        for node in ast.walk(tree)
        for name in (
            [a.name for a in node.names]
            if isinstance(node, ast.Import)
            else [node.module or ""]
            if isinstance(node, ast.ImportFrom)
            else []
        )
    }
    assert "pydantic_ai_harness" in tops
    assert "pydantic_ai" not in tops
    assert "pydantic_ai_harness" in sys.modules


def test_a_different_installed_version_fails_loudly():
    harness.check_version("0.82.0")
    with pytest.raises(ImportError, match=r"0\.82\.0.*0\.83\.0"):
        harness.check_version("0.83.0")
